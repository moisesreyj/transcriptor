package app.transcriptor.grabadora

import android.content.Context
import org.json.JSONObject
import java.time.Duration
import java.time.LocalDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

/**
 * Qué está haciendo el PC: lo deja "vigilar" en `<bóveda>/.avisos/estado.json` (llega por Syncthing).
 * El PC lo reescribe cada 5 minutos aunque no haga nada: si la hora `pc` es vieja, está apagado o
 * Syncthing no está pasando los cambios.
 */
class EstadoPc(private val context: Context) {
    data class Linea(val texto: String, val nota: String)

    private val avisos = Avisos(context)

    fun leer(ahora: LocalDateTime = LocalDateTime.now()): Linea? {
        if (avisos.boveda == null) return null
        val uri = avisos.documento(".avisos/estado.json")
            ?: return Linea("💻 PC: aún no llega su estado (actualiza el transcriptor del PC).", "")
        val d = context.contentResolver.openInputStream(uri)?.use { JSONObject(it.readBytes().toString(Charsets.UTF_8)) }
            ?: return null
        return describir(d, ahora)
    }

    companion object {
        private const val SIN_NOTICIAS_MIN = 15L
        private val DIA = DateTimeFormatter.ofPattern("d MMM", Locale("es", "CO"))

        private fun fecha(texto: String?): LocalDateTime? =
            texto?.takeIf { it.isNotEmpty() }?.let { runCatching { LocalDateTime.parse(it) }.getOrNull() }

        fun hora(t: LocalDateTime): String =
            "${(t.hour + 11) % 12 + 1}:%02d ${if (t.hour < 12) "a. m." else "p. m."}".format(t.minute)

        fun cuando(t: LocalDateTime, ahora: LocalDateTime): String {
            val hora = hora(t)
            return when (t.toLocalDate()) {
                ahora.toLocalDate() -> "hoy $hora"
                ahora.toLocalDate().minusDays(1) -> "ayer $hora"
                else -> "${t.format(DIA)} $hora"
            }
        }

        private fun hace(d: Duration): String = when {
            d.toMinutes() < 60 -> "${d.toMinutes()} min"
            d.toHours() < 48 -> "${d.toHours()} h"
            else -> "${d.toDays()} días"
        }

        /** El texto que se muestra: separado para poder probarlo sin el celular. */
        fun describir(d: JSONObject, ahora: LocalDateTime): Linea {
            val lineas = mutableListOf<String>()
            val pc = fecha(d.optString("pc"))
            val sinNoticias = pc == null || Duration.between(pc, ahora).toMinutes() > SIN_NOTICIAS_MIN
            val enCola = d.optInt("en_cola", 0)
            val procesando = d.optJSONObject("procesando")
            if (sinNoticias) {
                lineas += "⚠️ Sin noticias del PC desde hace ${pc?.let { hace(Duration.between(it, ahora)) } ?: "mucho"}" +
                    " (¿apagado o Syncthing detenido?)."
                if (procesando != null) lineas += "Lo último que supe: procesando ${procesando.optString("archivo")}."
            } else if (procesando != null) {
                val desde = fecha(procesando.optString("desde"))
                lineas += "⏳ ${procesando.optString("etapa", "Procesando")}: ${procesando.optString("archivo")}" +
                    (desde?.let { " (desde las ${hora(it)})" } ?: "")
                if (enCola > 0) lineas += "Faltan $enCola más."
            } else if (enCola > 0) {
                lineas += "⏳ $enCola grabación(es) en cola."
            } else {
                lineas += "✅ PC al día: nada por procesar."
            }
            val ultimo = d.optJSONObject("ultimo")
            val tUltimo = fecha(ultimo?.optString("cuando"))
            if (ultimo != null && ultimo.optString("titulo").isNotEmpty()) {
                lineas += "Última: ${ultimo.optString("titulo")}" + (tUltimo?.let { " · ${cuando(it, ahora)}" } ?: "")
            }
            val error = d.optJSONObject("error")
            val tError = fecha(error?.optString("cuando"))
            if (error != null && tError != null && (tUltimo == null || tError.isAfter(tUltimo)) &&
                Duration.between(tError, ahora).toHours() < 24
            ) {
                lineas += "⚠️ Falló ${error.optString("archivo")}: ${error.optString("texto")}"
            }
            return Linea(lineas.joinToString("\n"), ultimo?.optString("nota").orEmpty())
        }
    }
}
