package app.transcriptor.grabadora

import android.content.Context
import android.net.Uri
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document

/**
 * Copia las grabaciones nuevas de la grabadora (carpeta REC_FILE) a una carpeta del celular
 * que Syncthing envía al PC. Todo con el Storage Access Framework: la app solo ve las carpetas
 * que el usuario eligió una vez.
 */
class Importador(context: Context) {
    private val prefs = context.getSharedPreferences("grabadora", Context.MODE_PRIVATE)
    private val resolver = context.contentResolver

    var origenes: Set<String>
        get() = prefs.getStringSet("origenes", emptySet())!!.toSet()
        set(v) = prefs.edit().putStringSet("origenes", v).apply()

    /** Al cambiar el destino se olvida lo ya copiado: hay que copiarlo de nuevo al lugar nuevo. */
    var destino: String?
        get() = prefs.getString("destino", null)
        set(v) {
            if (v != destino) prefs.edit().putString("destino", v).remove("importados").apply()
        }

    private fun importados(): MutableSet<String> = prefs.getStringSet("importados", emptySet())!!.toMutableSet()

    data class Doc(val id: String, val uri: Uri, val nombre: String, val tam: Long, val fecha: Long, val esCarpeta: Boolean)

    data class Resultado(
        val copiados: List<String>, val pendientes: Int, val error: String?, val sinConectar: Int,
        val borrados: Int = 0, val sinPermisoBorrar: Boolean = false,
    )

    private fun hijos(arbol: Uri, docId: String): List<Doc> {
        val cols = arrayOf(
            Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME, Document.COLUMN_SIZE,
            Document.COLUMN_LAST_MODIFIED, Document.COLUMN_MIME_TYPE,
        )
        val res = mutableListOf<Doc>()
        resolver.query(DocumentsContract.buildChildDocumentsUriUsingTree(arbol, docId), cols, null, null, null)?.use { c ->
            while (c.moveToNext()) {
                val id = c.getString(0)
                res += Doc(
                    id, DocumentsContract.buildDocumentUriUsingTree(arbol, id), c.getString(1) ?: "",
                    if (c.isNull(2)) 0 else c.getLong(2), if (c.isNull(3)) 0 else c.getLong(3),
                    c.getString(4) == Document.MIME_TYPE_DIR,
                )
            }
        }
        return res
    }

    private fun nombreRaiz(arbol: Uri): String {
        val uri = DocumentsContract.buildDocumentUriUsingTree(arbol, DocumentsContract.getTreeDocumentId(arbol))
        resolver.query(uri, arrayOf(Document.COLUMN_DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) return c.getString(0) ?: ""
        }
        return ""
    }

    /** True si la grabadora (o la carpeta elegida) está conectada y se puede leer. */
    fun disponible(origen: String): Boolean = try {
        val arbol = Uri.parse(origen)
        hijos(arbol, DocumentsContract.getTreeDocumentId(arbol))
        true
    } catch (e: Exception) {
        false
    }

    /** Audios dentro de una carpeta REC_FILE (memoria interna: REC_FILE, microSD: PRIVATE/SONY/REC_FILE). */
    fun audios(origen: String): List<Doc> {
        val arbol = Uri.parse(origen)
        val res = mutableListOf<Doc>()
        fun recorrer(docId: String, dentro: Boolean) {
            for (d in hijos(arbol, docId)) {
                if (d.nombre.startsWith(".")) continue
                if (d.esCarpeta) recorrer(d.id, dentro || d.nombre.equals(CARPETA, ignoreCase = true))
                else if (dentro && d.nombre.substringAfterLast('.', "").lowercase() in EXTENSIONES) res += d
            }
        }
        recorrer(DocumentsContract.getTreeDocumentId(arbol), nombreRaiz(arbol).equals(CARPETA, ignoreCase = true))
        return res.sortedBy { it.nombre }
    }

    fun importar(avisar: (String) -> Unit = {}): Resultado {
        val dest = destino?.let(Uri::parse) ?: return Resultado(emptyList(), 0, "Falta elegir la carpeta de destino.", 0)
        val destId = DocumentsContract.getTreeDocumentId(dest)
        val destDoc = DocumentsContract.buildDocumentUriUsingTree(dest, destId)
        val registro = importados()
        val copiados = mutableListOf<String>()
        var sinConectar = 0

        val nuevos = mutableListOf<Doc>()
        val antiguos = mutableListOf<Doc>()  // copiados en otra conexión y con más de DIAS_BORRAR días
        val limite = System.currentTimeMillis() - DIAS_BORRAR * 86_400_000L
        for (origen in origenes) {
            if (!disponible(origen)) { sinConectar++; continue }
            for (d in audios(origen)) {
                if (clave(d) !in registro) nuevos += d
                else if (DIAS_BORRAR > 0 && d.fecha in 1 until limite) antiguos += d
            }
        }
        // Se actualiza al copiar: la grabadora puede tener dos archivos con el mismo nombre en carpetas distintas
        val existentes = hijos(dest, destId).associate { it.nombre to it.tam }.toMutableMap()

        for ((i, d) in nuevos.withIndex()) {
            avisar("Copiando ${i + 1} de ${nuevos.size}: ${d.nombre}")
            val previo = existentes[d.nombre]
            if (previo != null && previo == d.tam) {  // ya estaba (copiado a mano o repetido en la grabadora)
                registro += clave(d); guardar(registro); continue
            }
            val nombre = if (previo == null) d.nombre else libre(d.nombre, existentes.keys)
            var parcial: Uri? = null
            try {
                // Nombre oculto mientras copia: Syncthing y el PC ignoran los archivos que empiezan con "."
                parcial = DocumentsContract.createDocument(resolver, destDoc, "application/octet-stream", ".$nombre.parcial")
                    ?: throw IllegalStateException("No se pudo crear el archivo en el destino")
                val copiado = resolver.openInputStream(d.uri)!!.use { ent ->
                    resolver.openOutputStream(parcial!!, "w")!!.use { sal -> ent.copyTo(sal, 1 shl 16) }
                }
                if (copiado != d.tam) throw IllegalStateException("Copia incompleta ($copiado de ${d.tam} bytes)")
                DocumentsContract.renameDocument(resolver, parcial!!, nombre)
                    ?: throw IllegalStateException("No se pudo renombrar ${d.nombre}")
                parcial = null
                registro += clave(d); guardar(registro)
                existentes[nombre] = d.tam
                copiados += nombre
            } catch (e: Exception) {
                parcial?.let { runCatching { DocumentsContract.deleteDocument(resolver, it) } }
                return Resultado(copiados, nuevos.size - copiados.size, "Se interrumpió con ${d.nombre}: ${e.message}", sinConectar)
            }
        }
        // Lo ya copiado hace tiempo se borra de la grabadora para que no se llene
        var borrados = 0
        var sinPermiso = false
        for (d in antiguos) {
            try {
                if (DocumentsContract.deleteDocument(resolver, d.uri)) borrados++
            } catch (e: SecurityException) {
                sinPermiso = true  // grabadora agregada con una versión anterior: solo permiso de lectura
                break
            } catch (e: Exception) {
                // se intenta de nuevo en la próxima conexión
            }
        }
        return Resultado(copiados, 0, null, sinConectar, borrados, sinPermiso)
    }

    private fun guardar(registro: Set<String>) = prefs.edit().putStringSet("importados", registro).apply()

    companion object {
        const val CARPETA = "REC_FILE"
        /** Días que una grabación ya copiada se queda en la grabadora antes de borrarla. */
        const val DIAS_BORRAR = 7
        val EXTENSIONES = setOf("mp3", "wav", "m4a", "wma", "aac", "flac", "ogg", "opus")

        fun clave(d: Doc) = "${d.nombre}|${d.tam}|${d.fecha}"

        fun libre(nombre: String, usados: Set<String>): String {
            val base = nombre.substringBeforeLast('.'); val ext = nombre.substringAfterLast('.', "")
            var n = 2
            while (true) {
                val candidato = if (ext.isEmpty()) "${base}_$n" else "${base}_$n.$ext"
                if (candidato !in usados) return candidato
                n++
            }
        }
    }
}
