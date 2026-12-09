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
 * Notas de voz de WhatsApp sin exportar el chat: cada 15 minutos copia las nuevas de la carpeta
 * `Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Voice Notes` (una subcarpeta por semana)
 * a `<destino>/whatsapp/audios/`. Syncthing las lleva al PC, que las transcribe y busca su chat
 * con la hora de la notificación "🎤 Mensaje de voz".
 *
 * Al copiar se pierde la fecha de modificación, así que la hora original de cada audio queda en
 * `<destino>/whatsapp/audios/notas_de_voz.jsonl` (`{"archivo": ..., "ts": ...}`).
 */
class NotasDeVoz(private val context: Context) {
    private val prefs = context.getSharedPreferences("notas_de_voz", Context.MODE_PRIVATE)
    private val resolver = context.contentResolver

    /** Carpeta "WhatsApp Voice Notes" elegida con el selector de Android. */
    var carpeta: String?
        get() = prefs.getString("carpeta", null)
        set(v) {
            // Al elegirla, solo se copian las de la última semana: no todo el historial
            prefs.edit().putString("carpeta", v)
                .putLong("desde", System.currentTimeMillis() - DIAS_ATRAS * DIA).apply()
        }

    /** Ya copiadas: nombre → hora del audio. Se olvidan las de hace más de [DIAS_RECORDAR] días. */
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

    data class Audio(val nombre: String, val uri: Uri, val ts: Long)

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

    /** Audios de la carpeta (y de sus subcarpetas semanales) modificados desde `desde`. */
    fun audios(desde: Long): List<Audio> {
        val arbol = Uri.parse(carpeta ?: return emptyList())
        val res = mutableListOf<Audio>()
        fun recorrer(docId: String, nivel: Int) {
            for ((id, nombre, info) in hijos(arbol, docId)) {
                val (tipo, ts) = info
                if (nombre.startsWith(".")) continue  // .nomedia, archivos a medio descargar
                if (tipo == Document.MIME_TYPE_DIR) {
                    if (nivel == 0 && (ts == 0L || ts >= desde)) recorrer(id, 1)  // semanas viejas: no cambian
                } else if (nombre.substringAfterLast('.', "").lowercase() in RecibirChat.AUDIOS && ts >= desde) {
                    res += Audio(nombre, DocumentsContract.buildDocumentUriUsingTree(arbol, id), ts)
                }
            }
        }
        recorrer(DocumentsContract.getTreeDocumentId(arbol), 0)
        return res.sortedBy { it.ts }
    }

    /** Copia las notas de voz nuevas al destino. Devuelve cuántas copió. */
    @Synchronized
    fun copiar(): Int {
        if (carpeta == null) return 0
        val buzon = Buzon(context)
        if (!buzon.listo) return 0
        val ahora = System.currentTimeMillis()
        val limite = maxOf(prefs.getLong("desde", 0), ahora - DIAS_RECORDAR * DIA)
        val copiadas = copiadas()
        var n = 0
        try {
            for (a in audios(limite)) {
                if (a.nombre in copiadas) continue
                if (a.ts > ahora - RECIENTE) continue  // puede estar descargándose: en la próxima vuelta
                // Si ya llegó con un chat exportado, no se copia otra vez, pero sí se anota su hora
                if (!buzon.existe(CARPETA, a.nombre)) {
                    val destino = buzon.archivo(CARPETA, a.nombre)
                    resolver.openInputStream(a.uri)!!.use { ent ->
                        resolver.openOutputStream(destino, "wt")!!.use { sal -> ent.copyTo(sal, 1 shl 16) }
                    }
                    n++
                }
                buzon.agregar(CARPETA, INDICE, JSONObject().put("archivo", a.nombre).put("ts", a.ts).toString() + "\n")
                copiadas[a.nombre] = a.ts
            }
        } finally {
            guardar(copiadas, limite)
        }
        return n
    }

    companion object {
        private const val TRABAJO = 2
        private const val DIA = 24 * 60 * 60 * 1000L
        private const val DIAS_ATRAS = 7L
        private const val DIAS_RECORDAR = 60L
        private const val RECIENTE = 60 * 1000L
        const val CARPETA = "whatsapp/audios"
        const val INDICE = "notas_de_voz.jsonl"

        /** Donde WhatsApp guarda las notas de voz (Android 11 en adelante); el selector abre ahí. */
        val INICIAL: Uri = DocumentsContract.buildDocumentUri(
            "com.android.externalstorage.documents",
            "primary:Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Voice Notes",
        )

        /** ¿Es la carpeta de notas de voz (de WhatsApp o WhatsApp Business), y no una semana suelta? */
        fun esCarpetaDeVoz(arbol: Uri) = DocumentsContract.getTreeDocumentId(arbol).endsWith("Voice Notes")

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

class NotasDeVozJob : JobService() {
    override fun onStartJob(params: JobParameters): Boolean {
        thread {
            runCatching { NotasDeVoz(this).copiar() }
                .onFailure { android.util.Log.w("transcriptor", "No se pudieron copiar las notas de voz", it) }
            jobFinished(params, false)
        }
        return true
    }

    override fun onStopJob(params: JobParameters) = true
}
