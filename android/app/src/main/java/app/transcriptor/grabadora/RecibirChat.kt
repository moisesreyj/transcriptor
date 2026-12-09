package app.transcriptor.grabadora

import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.OpenableColumns
import android.widget.Toast
import kotlin.concurrent.thread

/**
 * Destino de "Compartir" para los chats exportados de WhatsApp (Exportar chat → Segundo cerebro).
 * Copia el .txt (o el .zip) a `<destino>/whatsapp/` y las notas de voz a `<destino>/whatsapp/audios/`;
 * Syncthing los lleva al PC, donde se transcriben.
 * Las fotos, videos y documentos solo se copian de los chats elegidos (la primera vez que llegan
 * archivos de un chat se pregunta), a `<destino>/whatsapp/archivos/<chat>/`.
 */
class RecibirChat : Activity() {
    private class Adjunto(val uri: Uri, val nombre: String) {
        val ext = nombre.substringAfterLast('.', "").lowercase()
        val esChat get() = ext == "txt" || ext == "zip"
        val esAudio get() = ext in AUDIOS
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val buzon = Buzon(this)
        if (!buzon.listo) {
            terminar("Primero abre la app y elige la carpeta de destino (la que Syncthing envía al PC).")
            return
        }
        val uris = adjuntos(intent)
        thread {
            val todos = uris.mapNotNull { u -> nombreDe(u)?.let { Adjunto(u, it) } }
            val chat = todos.firstOrNull { it.esChat }?.let { nombreChat(it.nombre) }
            val hayArchivos = todos.any { !it.esChat && !it.esAudio }
            runOnUiThread {
                val decision = chat?.let { ChatsConArchivos.decision(this, it) }
                if (chat != null && hayArchivos && decision == null) {
                    AlertDialog.Builder(this)
                        .setTitle("Fotos y videos de «$chat»")
                        .setMessage("¿Guardar también las fotos, videos y documentos de este chat en el segundo cerebro?")
                        .setPositiveButton("Sí, siempre") { _, _ -> ChatsConArchivos.elegir(this, chat, true); guardar(buzon, todos, chat, true) }
                        .setNegativeButton("No, solo texto y audios") { _, _ -> ChatsConArchivos.elegir(this, chat, false); guardar(buzon, todos, chat, false) }
                        .setCancelable(false)
                        .show()
                } else {
                    guardar(buzon, todos, chat, decision == true)
                }
            }
        }
    }

    private fun guardar(buzon: Buzon, todos: List<Adjunto>, chat: String?, conArchivos: Boolean) {
        thread {
            val texto = try {
                var chats = 0
                var audios = 0
                var archivos = 0
                for (a in todos) {
                    val (carpeta, tipo) = when {
                        a.ext == "txt" -> "whatsapp" to "text/plain"
                        a.ext == "zip" -> "whatsapp" to "application/zip"
                        a.esAudio -> "whatsapp/audios" to "application/octet-stream"
                        conArchivos && chat != null -> "whatsapp/archivos/${carpetaDe(chat)}" to "application/octet-stream"
                        else -> continue  // fotos, videos y documentos de los demás chats no se copian
                    }
                    val nuevo = carpeta == "whatsapp" || !buzon.existe(carpeta, a.nombre)
                    // Audios y archivos no cambian: si ya llegaron en otra exportación, no se copian otra vez
                    if (nuevo) {
                        val destino = buzon.archivo(carpeta, a.nombre, tipo)
                        contentResolver.openInputStream(a.uri)!!.use { ent ->
                            contentResolver.openOutputStream(destino, "wt")!!.use { sal -> ent.copyTo(sal, 1 shl 16) }
                        }
                    }
                    when {
                        carpeta == "whatsapp" -> chats++
                        a.esAudio -> audios++
                        else -> archivos++
                    }
                }
                if (chats == 0) "Aquí solo se reciben chats exportados de WhatsApp (Exportar chat)."
                else {
                    val extra = listOfNotNull(
                        if (audios > 0) "$audios audio(s)" else null,
                        if (archivos > 0) "$archivos archivo(s)" else null,
                    ).joinToString(" y ")
                    if (extra.isEmpty()) "✅ Chat guardado: llega al PC y aparece en Obsidian en unos minutos."
                    else "✅ Chat, $extra guardados: llegan al PC y aparecen en Obsidian."
                }
            } catch (e: Exception) {
                "⚠️ No se pudo guardar el chat: ${e.message ?: e}"
            }
            runOnUiThread { terminar(texto) }
        }
    }

    private fun terminar(texto: String) {
        Toast.makeText(this, texto, Toast.LENGTH_LONG).show()
        finish()
    }

    private fun adjuntos(intent: Intent?): List<Uri> {
        @Suppress("DEPRECATION")
        return when (intent?.action) {
            Intent.ACTION_SEND -> listOfNotNull(intent.getParcelableExtra(Intent.EXTRA_STREAM))
            Intent.ACTION_SEND_MULTIPLE -> intent.getParcelableArrayListExtra<Uri>(Intent.EXTRA_STREAM).orEmpty()
            else -> emptyList()
        }
    }

    private fun nombreDe(uri: Uri): String? {
        contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst() && !c.isNull(0)) return c.getString(0).replace('/', '_')
        }
        return uri.lastPathSegment?.substringAfterLast('/')
    }

    companion object {
        val AUDIOS = setOf("opus", "ogg", "m4a", "mp3", "aac", "amr", "wav")
        private val PREFIJOS = listOf("chat de whatsapp con ", "whatsapp chat with ", "whatsapp chat - ", "conversa do whatsapp com ")

        /** "Chat de WhatsApp con Inteq Solutions.txt" → "Inteq Solutions" (igual que en el PC). */
        fun nombreChat(archivo: String): String {
            val nombre = archivo.substringBeforeLast('.')
            val prefijo = PREFIJOS.firstOrNull { nombre.lowercase().startsWith(it) }
            return (if (prefijo != null) nombre.substring(prefijo.length) else nombre).trim()
        }

        fun carpetaDe(chat: String) = chat.replace(Regex("""[\\/:*?"<>|]"""), "_").trim().ifEmpty { "Sin nombre" }
    }
}

/**
 * Chats de los que se guardan fotos, videos y documentos (y los que no: para no volver a preguntar).
 * También recuerda los chats de WhatsApp vistos en las notificaciones (para poder elegirlos sin
 * exportarlos) y la hora de los avisos de fotos de los chats elegidos (para copiar solo esas fotos).
 * La lista de elegidos se deja en `<destino>/whatsapp/chats_con_archivos.json` para el PC.
 */
object ChatsConArchivos {
    private const val MAX_VISTOS = 300
    private const val DIAS_AVISOS = 3L
    private val AVISO_FOTO = Regex("""^\s*(📷|📸)|^(foto|photo|imagen|image)$""", RegexOption.IGNORE_CASE)

    private fun prefs(c: Context) = c.getSharedPreferences("chats_archivos", Context.MODE_PRIVATE)
    private fun conjunto(c: Context, clave: String) = prefs(c).getStringSet(clave, emptySet())!!.toMutableSet()

    fun decision(c: Context, chat: String): Boolean? = when (chat) {
        in conjunto(c, "si") -> true
        in conjunto(c, "no") -> false
        else -> null
    }

    @Synchronized
    fun elegir(c: Context, chat: String, si: Boolean) {
        val sis = conjunto(c, "si")
        val nos = conjunto(c, "no")
        if (si) { sis += chat; nos -= chat } else { nos += chat; sis -= chat }
        prefs(c).edit().putStringSet("si", sis).putStringSet("no", nos).commit()
        publicar(c)
    }

    /** Deja la lista de elegidos en el destino, para que el PC no guarde fotos de otros chats. */
    fun publicar(c: Context) {
        runCatching {
            val buzon = Buzon(c)
            if (!buzon.listo) return
            val json = org.json.JSONObject().put("chats", org.json.JSONArray(conjunto(c, "si").sorted())).toString()
            c.contentResolver.openOutputStream(buzon.archivo("whatsapp", "chats_con_archivos.json", "application/json"), "wt")!!
                .use { it.write(json.toByteArray(Charsets.UTF_8)) }
        }.onFailure { android.util.Log.w("transcriptor", "No se pudo guardar la lista de chats", it) }
    }

    /** Chat de WhatsApp visto en una notificación; si es el aviso de una foto de un chat elegido, anota su hora. */
    @Synchronized
    fun visto(c: Context, chat: String, texto: String, ts: Long) {
        val p = prefs(c)
        val vistos = p.getString("vistos", "")!!.split('\n').filter { it.isNotEmpty() && it != chat }.toMutableList()
        vistos += chat
        val editor = p.edit().putString("vistos", vistos.takeLast(MAX_VISTOS).joinToString("\n"))
        if (AVISO_FOTO.containsMatchIn(texto) && decision(c, chat) == true) {
            val limite = System.currentTimeMillis() - DIAS_AVISOS * 24 * 60 * 60 * 1000L
            val avisos = avisosDeFoto(c).filter { it >= limite } + ts
            editor.putString("avisos_foto", avisos.joinToString(","))
        }
        editor.apply()
    }

    fun avisosDeFoto(c: Context): List<Long> =
        prefs(c).getString("avisos_foto", "")!!.split(',').mapNotNull { it.toLongOrNull() }

    /** Chats para elegir: los ya decididos y los vistos en las notificaciones, con su decisión. */
    fun todos(c: Context): List<Pair<String, Boolean>> {
        val sis = conjunto(c, "si")
        val nombres = sis + conjunto(c, "no") + prefs(c).getString("vistos", "")!!.split('\n').filter { it.isNotEmpty() }
        return nombres.distinct().sortedBy { it.lowercase() }.map { it to (it in sis) }
    }
}
