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
 * Copia el .txt (o el .zip) a `<destino>/whatsapp/`; Syncthing lo lleva al PC.
 * Las fotos y audios que vengan con el chat no se copian.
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
                val guardados = uris.mapNotNull { uri ->
                    val nombre = nombreDe(uri) ?: return@mapNotNull null
                    val ext = nombre.substringAfterLast('.', "").lowercase()
                    if (ext != "txt" && ext != "zip") return@mapNotNull null
                    val tipo = if (ext == "zip") "application/zip" else "text/plain"
                    val destino = buzon.archivo("whatsapp", nombre, tipo)
                    contentResolver.openInputStream(uri)!!.use { ent ->
                        contentResolver.openOutputStream(destino, "wt")!!.use { sal -> ent.copyTo(sal, 1 shl 16) }
                    }
                    nombre
                }
                if (guardados.isEmpty()) "Aquí solo se reciben chats exportados de WhatsApp (Exportar chat)."
                else "✅ Chat guardado: llega al PC y aparece en Obsidian en unos minutos."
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
}
