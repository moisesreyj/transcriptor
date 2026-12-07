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

    data class Resultado(val copiados: List<String>, val pendientes: Int, val error: String?, val sinConectar: Int)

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
        for (origen in origenes) {
            if (!disponible(origen)) { sinConectar++; continue }
            nuevos += audios(origen).filter { clave(it) !in registro }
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
        return Resultado(copiados, 0, null, sinConectar)
    }

    private fun guardar(registro: Set<String>) = prefs.edit().putStringSet("importados", registro).apply()

    companion object {
        const val CARPETA = "REC_FILE"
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
