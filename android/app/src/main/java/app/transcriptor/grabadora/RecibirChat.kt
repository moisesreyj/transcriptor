package app.transcriptor.grabadora

import android.app.Activity
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.provider.OpenableColumns
import android.widget.Toast
import kotlin.concurrent.thread

/**
 * Destino de "Compartir" para los chats exportados de WhatsApp (Exportar chat → Grabadora).
 * Copia el .txt (o el .zip) a `<destino>/whatsapp/` y las notas de voz a `<destino>/whatsapp/audios/`;
 * Syncthing los lleva al PC, donde se transcriben.
 * Las fotos, videos y documentos que vengan con el chat no se copian.
 */
class RecibirChat : Activity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        val buzon = Buzon(this)
        if (!buzon.listo) {
            terminar("Primero abre la app y elige la carpeta de destino (la que Syncthing envía al PC).")
            return
        }
        val uris = adjuntos(intent)
        thread {
            val texto = try {
                var chats = 0
                var audios = 0
                for (uri in uris) {
                    val nombre = nombreDe(uri) ?: continue
                    val ext = nombre.substringAfterLast('.', "").lowercase()
                    val (carpeta, tipo) = when (ext) {
                        "txt" -> "whatsapp" to "text/plain"
                        "zip" -> "whatsapp" to "application/zip"
                        in AUDIOS -> "whatsapp/audios" to "application/octet-stream"
                        else -> continue  // fotos, videos y documentos no se copian
                    }
                    // Las notas de voz no cambian: si ya llegó en otra exportación, no se copia otra vez
                    if (carpeta != "whatsapp" && buzon.existe(carpeta, nombre)) { audios++; continue }
                    val destino = buzon.archivo(carpeta, nombre, tipo)
                    contentResolver.openInputStream(uri)!!.use { ent ->
                        contentResolver.openOutputStream(destino, "wt")!!.use { sal -> ent.copyTo(sal, 1 shl 16) }
                    }
                    if (carpeta == "whatsapp") chats++ else audios++
                }
                when {
                    chats == 0 -> "Aquí solo se reciben chats exportados de WhatsApp (Exportar chat)."
                    audios == 0 -> "✅ Chat guardado: llega al PC y aparece en Obsidian en unos minutos."
                    else -> "✅ Chat y $audios audio(s) guardados: en el PC se transcriben y aparecen en Obsidian."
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

    companion object {
        val AUDIOS = setOf("opus", "ogg", "m4a", "mp3", "aac", "amr", "wav")
    }

    private fun nombreDe(uri: Uri): String? {
        contentResolver.query(uri, arrayOf(OpenableColumns.DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst() && !c.isNull(0)) return c.getString(0).replace('/', '_')
        }
        return uri.lastPathSegment?.substringAfterLast('/')
    }
}
