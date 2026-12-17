package app.transcriptor.grabadora

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.job.JobInfo
import android.app.job.JobParameters
import android.app.job.JobScheduler
import android.app.job.JobService
import android.content.ComponentName
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.provider.DocumentsContract
import android.provider.DocumentsContract.Document
import org.json.JSONObject
import kotlin.concurrent.thread

/**
 * Avisos del PC: el transcriptor los deja en `<bóveda>/.avisos/avisos.json`, que llega por Syncthing.
 * Cada 15 minutos se revisa ese archivo y se muestran como notificación los que aún no se han visto.
 * Nada pasa por internet. Al tocar la notificación se abre la nota en Obsidian.
 */
class Avisos(private val context: Context) {
    private val prefs = context.getSharedPreferences("avisos", Context.MODE_PRIVATE)
    private val resolver = context.contentResolver

    /** Carpeta de la bóveda en el celular (la que sincroniza Syncthing). Al cambiarla, no avisa de lo viejo. */
    var boveda: String?
        get() = prefs.getString("boveda", null)
        set(v) = prefs.edit().putString("boveda", v).remove("ultimo").apply()

    data class Aviso(val id: Long, val titulo: String, val texto: String, val nota: String)

    private fun hijo(arbol: Uri, docId: String, nombre: String): String? {
        val cols = arrayOf(Document.COLUMN_DOCUMENT_ID, Document.COLUMN_DISPLAY_NAME)
        resolver.query(DocumentsContract.buildChildDocumentsUriUsingTree(arbol, docId), cols, null, null, null)?.use { c ->
            while (c.moveToNext()) if (c.getString(1) == nombre) return c.getString(0)
        }
        return null
    }

    /** Archivo de la bóveda por su ruta ("Voces/x/y.wav"), o null si no está (o no ha llegado). */
    fun documento(ruta: String): Uri? {
        val arbol = Uri.parse(boveda ?: return null)
        var id = DocumentsContract.getTreeDocumentId(arbol)
        for (nombre in ruta.split('/')) id = hijo(arbol, id, nombre) ?: return null
        return DocumentsContract.buildDocumentUriUsingTree(arbol, id)
    }

    fun nombreBoveda(): String {
        val arbol = Uri.parse(boveda ?: return "")
        val uri = DocumentsContract.buildDocumentUriUsingTree(arbol, DocumentsContract.getTreeDocumentId(arbol))
        resolver.query(uri, arrayOf(Document.COLUMN_DISPLAY_NAME), null, null, null)?.use { c ->
            if (c.moveToFirst()) return c.getString(0) ?: ""
        }
        return ""
    }

    fun leer(): List<Aviso> {
        val arbol = Uri.parse(boveda ?: return emptyList())
        val carpeta = hijo(arbol, DocumentsContract.getTreeDocumentId(arbol), ".avisos") ?: return emptyList()
        val archivo = hijo(arbol, carpeta, "avisos.json") ?: return emptyList()
        val texto = resolver.openInputStream(DocumentsContract.buildDocumentUriUsingTree(arbol, archivo))
            ?.use { it.readBytes().toString(Charsets.UTF_8) } ?: return emptyList()
        val lista = JSONObject(texto).optJSONArray("avisos") ?: return emptyList()
        return (0 until lista.length()).map { i ->
            val a = lista.getJSONObject(i)
            Aviso(a.getLong("id"), a.optString("titulo"), a.optString("texto"), a.optString("nota"))
        }
    }

    /** Muestra los avisos nuevos. La primera vez solo marca como vistos los que ya había. Devuelve cuántos mostró. */
    fun revisar(): Int {
        val avisos = leer().sortedBy { it.id }
        val ultimo = prefs.getLong("ultimo", -1)
        if (avisos.isEmpty()) {
            if (ultimo < 0) prefs.edit().putLong("ultimo", 0).apply()  // aún no hay avisos: todos los que lleguen son nuevos
            return 0
        }
        prefs.edit().putLong("ultimo", avisos.last().id).apply()
        if (ultimo < 0) return 0
        val nuevos = avisos.filter { it.id > ultimo }.takeLast(MAX_DE_UNA_VEZ)
        nuevos.forEach(::notificar)
        return nuevos.size
    }

    private fun notificar(a: Aviso) {
        val nm = context.getSystemService(NotificationManager::class.java)
        nm.createNotificationChannel(NotificationChannel(CANAL, "Avisos del segundo cerebro", NotificationManager.IMPORTANCE_DEFAULT))
        val abrir = if (a.nota.isNotEmpty()) {
            Intent(Intent.ACTION_VIEW, Uri.parse(
                "obsidian://open?vault=${Uri.encode(nombreBoveda())}&file=${Uri.encode(a.nota)}"
            ))
        } else {
            context.packageManager.getLaunchIntentForPackage("md.obsidian")
        } ?: Intent(context, MainActivity::class.java)
        val pendiente = PendingIntent.getActivity(
            context, a.id.toInt(), abrir.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
            PendingIntent.FLAG_IMMUTABLE or PendingIntent.FLAG_UPDATE_CURRENT,
        )
        val constructor = Notification.Builder(context, CANAL)
            .setSmallIcon(android.R.drawable.ic_btn_speak_now)
            .setContentTitle(a.titulo)
            .setContentText(a.texto)
            .setStyle(Notification.BigTextStyle().bigText(a.texto))
            .setContentIntent(pendiente)
            .setAutoCancel(true)
        if ("por nombrar" in a.texto) {  // la grabación trae voces nuevas
            val clasificar = PendingIntent.getActivity(
                context, 0, Intent(context, ClasificarVoces::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                PendingIntent.FLAG_IMMUTABLE,
            )
            constructor.addAction(Notification.Action.Builder(null, "Clasificar voces", clasificar).build())
        }
        runCatching { nm.notify(a.id.toInt(), constructor.build()) }  // sin permiso de notificaciones no hace nada
    }

    companion object {
        private const val CANAL = "avisos"
        private const val TRABAJO = 1
        private const val MAX_DE_UNA_VEZ = 5

        /** Revisión cada 15 minutos (lo mínimo que permite Android), también tras reiniciar el celular. */
        fun programar(context: Context) {
            val js = context.getSystemService(JobScheduler::class.java)
            if (js.getPendingJob(TRABAJO) != null) return
            js.schedule(
                JobInfo.Builder(TRABAJO, ComponentName(context, AvisosJob::class.java))
                    .setPeriodic(15 * 60 * 1000L)
                    .setPersisted(true)
                    .build()
            )
        }
    }
}

class AvisosJob : JobService() {
    override fun onStartJob(params: JobParameters): Boolean {
        thread {
            runCatching { Avisos(this).revisar() }
            jobFinished(params, false)
        }
        return true
    }

    override fun onStopJob(params: JobParameters) = true
}
