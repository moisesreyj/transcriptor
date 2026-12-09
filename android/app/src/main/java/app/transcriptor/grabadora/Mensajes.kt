package app.transcriptor.grabadora

import android.app.Notification
import android.content.ComponentName
import android.content.Context
import android.net.Uri
import android.os.Bundle
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import android.provider.Settings
import android.service.notification.NotificationListenerService
import android.service.notification.StatusBarNotification
import org.json.JSONObject
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.Executors

/**
 * Mensajes al segundo cerebro: guarda en la carpeta de destino (la que Syncthing envía al PC)
 * los mensajes de WhatsApp y Teams que llegan como notificación, y los chats exportados de WhatsApp.
 *
 * - Notificaciones: `<destino>/mensajes/AAAA-MM-DD.jsonl`, una línea JSON por mensaje.
 * - Chats exportados: `<destino>/whatsapp/<nombre del archivo>` (.txt o .zip; se reemplaza al volver a exportar).
 *
 * En el PC, el transcriptor los convierte en notas de Obsidian, una por chat y día.
 */
class Buzon(context: Context) {
    private val resolver = context.contentResolver
    private val destino: Uri? = Importador(context).destino?.let(Uri::parse)

    val listo get() = destino != null

    private fun hijo(arbol: Uri, docId: String, nombre: String): String? {
        val cols = arrayOf(Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME)
        resolver.query(DocumentsContract.buildChildDocumentsUriUsingTree(arbol, docId), cols, null, null, null)?.use { c ->
            while (c.moveToNext()) if (c.getString(1) == nombre) return c.getString(0)
        }
        return null
    }

    /** Subcarpeta del destino ("whatsapp" o "whatsapp/audios"), creada si no existe. */
    private fun carpeta(ruta: String): Pair<Uri, String> {
        val arbol = destino ?: throw IllegalStateException("Falta elegir la carpeta de destino.")
        var id = DocumentsContract.getTreeDocumentId(arbol)
        for (nombre in ruta.split('/').filter { it.isNotEmpty() }) {
            id = hijo(arbol, id, nombre) ?: DocumentsContract.getDocumentId(
                DocumentsContract.createDocument(
                    resolver, DocumentsContract.buildDocumentUriUsingTree(arbol, id), Document.MIME_TYPE_DIR, nombre,
                ) ?: throw IllegalStateException("No se pudo crear la carpeta $nombre")
            )
        }
        return arbol to id
    }

    fun existe(subcarpeta: String, nombre: String): Boolean {
        val (arbol, carpeta) = carpeta(subcarpeta)
        return hijo(arbol, carpeta, nombre) != null
    }

    /** Documento `nombre` dentro de la subcarpeta, creado si no existe. */
    fun archivo(subcarpeta: String, nombre: String, tipo: String = "application/octet-stream"): Uri {
        val (arbol, carpeta) = carpeta(subcarpeta)
        hijo(arbol, carpeta, nombre)?.let { return DocumentsContract.buildDocumentUriUsingTree(arbol, it) }
        return DocumentsContract.createDocument(
            resolver, DocumentsContract.buildDocumentUriUsingTree(arbol, carpeta), tipo, nombre,
        ) ?: throw IllegalStateException("No se pudo crear $nombre")
    }

    /** Agrega líneas al archivo del día (modo "wa": no reescribe lo anterior). */
    fun anotar(lineas: List<Pair<Long, String>>) {
        val formato = SimpleDateFormat("yyyy-MM-dd", Locale.US)
        for ((dia, grupo) in lineas.groupBy { formato.format(Date(it.first)) }) {
            agregar("mensajes", "$dia.jsonl", grupo.joinToString("") { it.second + "\n" })
        }
    }

    /** Agrega texto al final de un archivo de la subcarpeta, creado si no existe. */
    fun agregar(subcarpeta: String, nombre: String, texto: String) {
        resolver.openOutputStream(archivo(subcarpeta, nombre), "wa")!!.use { sal ->
            sal.write(texto.toByteArray(Charsets.UTF_8))
        }
    }
}

/** Lee las notificaciones de WhatsApp y Teams y guarda sus mensajes (solo los que llegan). */
class CapturaMensajes : NotificationListenerService() {
    private val escritor = Executors.newSingleThreadExecutor()
    private val vistos by lazy { Vistos(this) }

    override fun onNotificationPosted(sbn: StatusBarNotification) {
        val app = APPS[sbn.packageName] ?: return
        val n = sbn.notification ?: return
        if (n.flags and (Notification.FLAG_GROUP_SUMMARY or Notification.FLAG_ONGOING_EVENT) != 0) return
        if (n.category == Notification.CATEGORY_CALL) return
        val mensajes = extraer(app, n.extras, sbn.postTime)
        if (mensajes.isEmpty()) return
        escritor.execute {
            val nuevos = mensajes.filter { vistos.agregar(it.clave) }
            if (nuevos.isEmpty()) return@execute
            runCatching {
                Buzon(this).anotar(nuevos.map { it.ts to it.json() })
                vistos.guardar()
                for (m in nuevos) if (m.app.startsWith("WhatsApp")) ChatsConArchivos.visto(this, m.chat, m.texto, m.ts)
            }.onFailure { e ->
                nuevos.forEach { vistos.quitar(it.clave) }  // se intenta de nuevo si vuelve a aparecer
                android.util.Log.w("transcriptor", "No se pudo guardar el mensaje", e)
            }
        }
    }

    data class Mensaje(val app: String, val chat: String, val grupo: Boolean, val de: String, val texto: String, val ts: Long) {
        val clave get() = "$app|$chat|$de|$ts|${texto.hashCode()}"
        fun json(): String = JSONObject()
            .put("app", app).put("chat", chat).put("grupo", grupo).put("de", de).put("texto", texto).put("ts", ts)
            .toString()
    }

    companion object {
        val APPS = mapOf(
            "com.whatsapp" to "WhatsApp",
            "com.whatsapp.w4b" to "WhatsApp Business",
            "com.microsoft.teams" to "Teams",
        )
        /** "Familia (3 mensajes)" o "Familia: Juan" → "Familia" */
        private val CONTADOR = Regex("""\s*\(\d+ (mensajes|messages|mensajes nuevos)\)\s*$""", RegexOption.IGNORE_CASE)

        private fun limpiarChat(texto: String) = texto.replace(CONTADOR, "").trim()

        /** Mensajes de una notificación: los de MessagingStyle, o el título y el texto si no tiene. */
        fun extraer(app: String, extras: Bundle, publicada: Long): List<Mensaje> {
            val titulo = extras.getCharSequence(Notification.EXTRA_TITLE)?.toString()?.trim().orEmpty()
            val conversacion = extras.getCharSequence(Notification.EXTRA_CONVERSATION_TITLE)?.toString()?.trim().orEmpty()
            val grupo = extras.getBoolean("android.isGroupConversation", conversacion.isNotEmpty())
            val chat = limpiarChat(conversacion.ifEmpty { titulo.substringBefore(": ") })
            val lista = extras.getParcelableArray(Notification.EXTRA_MESSAGES)
            if (lista != null && lista.isNotEmpty()) {
                return lista.mapNotNull { p ->
                    val b = p as? Bundle ?: return@mapNotNull null
                    val texto = b.getCharSequence("text")?.toString()?.trim().orEmpty()
                    if (texto.isEmpty()) return@mapNotNull null
                    // Sin remitente = la persona dueña del celular (respuesta desde la notificación)
                    val de = b.getCharSequence("sender")?.toString()?.trim()
                        ?: personaDe(b) ?: "Yo"
                    Mensaje(app, chat.ifEmpty { de }, grupo, de, texto, b.getLong("time", publicada))
                }
            }
            val texto = extras.getCharSequence(Notification.EXTRA_TEXT)?.toString()?.trim().orEmpty()
            if (titulo.isEmpty() || texto.isEmpty()) return emptyList()
            val de = if (": " in titulo) titulo.substringAfter(": ") else titulo
            // Sin hora del mensaje: se agrupa por minuto para no repetirlo si la notificación se actualiza
            return listOf(Mensaje(app, chat.ifEmpty { de }, grupo, de, texto, publicada / 60_000 * 60_000))
        }

        private fun personaDe(b: Bundle): String? = runCatching {
            @Suppress("DEPRECATION")
            (b.getParcelable<android.app.Person>("sender_person"))?.name?.toString()
        }.getOrNull()

        fun activa(context: Context): Boolean {
            val activas = Settings.Secure.getString(context.contentResolver, "enabled_notification_listeners") ?: return false
            val yo = ComponentName(context, CapturaMensajes::class.java).flattenToString()
            return activas.split(':').any { it == yo }
        }
    }
}

/** Claves de los últimos mensajes guardados, para no repetirlos cuando la notificación se actualiza. */
class Vistos(context: Context) {
    private val prefs = context.getSharedPreferences("mensajes", Context.MODE_PRIVATE)
    private val claves = LinkedHashSet<String>(prefs.getString("vistos", "")!!.split('\n').filter { it.isNotEmpty() })

    fun agregar(clave: String): Boolean = claves.add(clave)
    fun quitar(clave: String) { claves.remove(clave) }

    fun guardar() {
        while (claves.size > MAX) claves.remove(claves.first())
        prefs.edit().putString("vistos", claves.joinToString("\n")).apply()
    }

    companion object { private const val MAX = 3000 }
}
