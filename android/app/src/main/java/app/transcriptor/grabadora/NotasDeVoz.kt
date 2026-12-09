package app.transcriptor.grabadora

import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * Notas de voz y fotos de WhatsApp sin exportar el chat: cada 15 minutos copia las nuevas de las
 * carpetas de WhatsApp al destino. Syncthing las lleva al PC, que busca su chat con la hora de la
 * notificación ("🎤 Mensaje de voz", "📷 Foto").
 *
 * - Notas de voz: `Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Voice Notes` (una subcarpeta
 *   por semana) → `<destino>/whatsapp/audios/`. Todas: el PC las transcribe.
 * - Fotos: `.../Media/WhatsApp Images` (las recibidas; `Sent` y `Private` no) →
 *   `<destino>/whatsapp/imagenes/`. Solo las que llegaron con el aviso de una foto de un chat elegido
 *   en [ChatsConArchivos]: las de los demás chats no salen del celular.
 *
 * Al copiar se pierde la fecha de modificación, así que la hora original de cada archivo queda en
 * `<carpeta>/<indice>` (`{"archivo": ..., "ts": ...}`).
 */
class MediosWhatsApp(private val context: Context, val tipo: Tipo) {
    class Tipo(
        val clave: String,
        val carpeta: String,
        val indice: String,
        val extensiones: Set<String>,
        val porSemana: Boolean,
        val inicial: Uri,
        val sufijo: String,
        val soloElegidos: Boolean,
    )

    private val prefs = context.getSharedPreferences(tipo.clave, Context.MODE_PRIVATE)
    private val resolver = context.contentResolver

    /** Carpeta de WhatsApp elegida con el selector de Android. */
    var carpeta: String?
        get() = prefs.getString("carpeta", null)
        set(v) {
            // Al elegirla, solo se copian los de la última semana: no todo el historial
            prefs.edit().putString("carpeta", v)
                .putLong("desde", System.currentTimeMillis() - DIAS_ATRAS * DIA).apply()
        }

    /** Ya copiados: nombre → hora. Se olvidan los de hace más de [DIAS_RECORDAR] días. */
    private fun copiadas(): MutableMap<String, Long> =
        prefs.getString("copiadas", "")!!.split('\n').mapNotNull { linea ->
            val partes = linea.split('\t')
            partes.getOrNull(1)?.toLongOrNull()?.let { partes[0] to it }
        }.toMap(LinkedHashMap())

    private fun guardar(copiadas: Map<String, Long>, limite: Long) {
        prefs.edit().putString(
            "copiadas", copiadas.filterValues { it >= limite }.entries.joinToString("\n") { "${it.key}\t${it.value}" },
        ).apply()
    }

    data class Archivo(val nombre: String, val uri: Uri, val ts: Long)

    private fun hijos(arbol: Uri, docId: String): List<Triple<String, String, Pair<String, Long>>> {
        val cols = arrayOf(
            Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_MIME_TYPE,
            Document.COLUMN_LAST_MODIFIED,
        )
        val res = mutableListOf<Triple<String, String, Pair<String, Long>>>()
        resolver.query(DocumentsContract.buildChildDocumentsUriUsingTree(arbol, docId), cols, null, null, null)?.use { c ->
            while (c.moveToNext()) res += Triple(c.getString(0), c.getString(1) ?: "", (c.getString(2) ?: "") to c.getLong(3))
        }
        return res
    }

    /** Archivos de la carpeta (y de sus subcarpetas semanales, si las tiene) modificados desde `desde`. */
    fun archivos(desde: Long): List<Archivo> {
        val arbol = Uri.parse(carpeta ?: return emptyList())
        val res = mutableListOf<Archivo>()
        fun recorrer(docId: String, nivel: Int) {
            for ((id, nombre, info) in hijos(arbol, docId)) {
                val (mime, ts) = info
                if (nombre.startsWith(".")) continue  // .nomedia, archivos a medio descargar
                if (mime == Document.MIME_TYPE_DIR) {
                    // Semanas viejas: no cambian. "Sent" y "Private" de las fotos: no se copian
                    if (tipo.porSemana && nivel == 0 && (ts == 0L || ts >= desde)) recorrer(id, 1)
                } else if (nombre.substringAfterLast('.', "").lowercase() in tipo.extensiones && ts >= desde) {
                    res += Archivo(nombre, DocumentsContract.buildDocumentUriUsingTree(arbol, id), ts)
                }
            }
        }
        recorrer(DocumentsContract.getTreeDocumentId(arbol), 0)
        return res.sortedBy { it.ts }
    }

    /** Copia los archivos nuevos al destino. Devuelve cuántos copió. */
    @Synchronized
    fun copiar(): Int {
        if (carpeta == null) return 0
        val buzon = Buzon(context)
        if (!buzon.listo) return 0
        val ahora = System.currentTimeMillis()
        val limite = maxOf(prefs.getLong("desde", 0), ahora - DIAS_RECORDAR * DIA)
        val copiadas = copiadas()
        val avisos = if (tipo.soloElegidos) ChatsConArchivos.avisosDeFoto(context) else emptyList()
        var n = 0
        try {
            for (a in archivos(limite)) {
                if (a.nombre in copiadas) continue
                if (a.ts > ahora - RECIENTE) continue  // puede estar descargándose: en la próxima vuelta
                // Fotos: solo si llegó el aviso de una foto de un chat elegido a esa misma hora
                if (tipo.soloElegidos && avisos.none { kotlin.math.abs(it - a.ts) <= VENTANA }) continue
                // Si ya llegó con un chat exportado, no se copia otra vez, pero sí se anota su hora
                if (!buzon.existe(tipo.carpeta, a.nombre)) {
                    val destino = buzon.archivo(tipo.carpeta, a.nombre)
                    resolver.openInputStream(a.uri)!!.use { ent ->
                        resolver.openOutputStream(destino, "wt")!!.use { sal -> ent.copyTo(sal, 1 shl 16) }
                    }
                    n++
                }
                buzon.agregar(tipo.carpeta, tipo.indice, JSONObject().put("archivo", a.nombre).put("ts", a.ts).toString() + "\n")
                copiadas[a.nombre] = a.ts
            }
        } finally {
            guardar(copiadas, limite)
        }
        return n
    }

    /** ¿Es la carpeta pedida (de WhatsApp o WhatsApp Business), y no una subcarpeta suelta? */
    fun esLaCarpeta(arbol: Uri) = DocumentsContract.getTreeDocumentId(arbol).endsWith(tipo.sufijo)

    companion object {
        private const val TRABAJO = 2
        private const val DIA = 24 * 60 * 60 * 1000L
        private const val DIAS_ATRAS = 7L
        private const val DIAS_RECORDAR = 60L
        private const val RECIENTE = 60 * 1000L
        /** Entre el aviso de la foto y el archivo (la foto se descarga al llegar el mensaje). */
        const val VENTANA = 2 * 60 * 1000L

        private fun inicial(carpeta: String): Uri = DocumentsContract.buildDocumentUri(
            "com.android.externalstorage.documents", "primary:Android/media/com.whatsapp/WhatsApp/Media/$carpeta",
        )

        val VOZ = Tipo(
            clave = "notas_de_voz", carpeta = "whatsapp/audios", indice = "notas_de_voz.jsonl",
            extensiones = RecibirChat.AUDIOS, porSemana = true, inicial = inicial("WhatsApp Voice Notes"),
            sufijo = "Voice Notes", soloElegidos = false,
        )
        val FOTOS = Tipo(
            clave = "fotos", carpeta = "whatsapp/imagenes", indice = "imagenes.jsonl",
            extensiones = setOf("jpg", "jpeg", "png", "webp", "gif", "heic"), porSemana = false,
            inicial = inicial("WhatsApp Images"), sufijo = "Images", soloElegidos = true,
        )

        fun todos(context: Context) = listOf(MediosWhatsApp(context, VOZ), MediosWhatsApp(context, FOTOS))

        /** Revisión cada 15 minutos (lo mínimo que permite Android), también tras reiniciar el celular. */
        fun programar(context: Context) {
            val js = context.getSystemService(JobScheduler::class.java)
            if (js.getPendingJob(TRABAJO) != null) return
            js.schedule(
                JobInfo.Builder(TRABAJO, ComponentName(context, NotasDeVozJob::class.java))
                    .setPeriodic(15 * 60 * 1000L)
                    .setPersisted(true)
                    .build()
            )
        }
    }
}

/** Copia las notas de voz y las fotos nuevas (el nombre se mantiene por el manifiesto). */
class NotasDeVozJob : JobService() {
    override fun onStartJob(params: JobParameters): Boolean {
        thread {
            for (m in MediosWhatsApp.todos(this)) {
                runCatching { m.copiar() }
                    .onFailure { android.util.Log.w("transcriptor", "No se pudo copiar de WhatsApp (${m.tipo.clave})", it) }
            }
            jobFinished(params, false)
        }
        return true
    }

    override fun onStopJob(params: JobParameters) = true
}
