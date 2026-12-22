package app.transcriptor.grabadora

import android.app.Activity
import android.content.Intent
import android.hardware.usb.UsbManager
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.provider.DocumentsContract
import android.view.Gravity
import android.widget.Button
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import kotlin.concurrent.thread

/**
 * Al conectar la Sony por OTG, Android abre esta pantalla: espera a que la memoria se monte,
 * copia las grabaciones nuevas a la carpeta que Syncthing envía al PC y avisa cuándo desconectar.
 */
class MainActivity : Activity() {
    private lateinit var importador: Importador
    private lateinit var avisos: Avisos
    private lateinit var voz: MediosWhatsApp
    private lateinit var fotos: MediosWhatsApp
    private lateinit var estado: TextView
    private lateinit var resumen: TextView
    private lateinit var clasificar: Button
    private lateinit var pc: TextView
    private val reloj = Handler(Looper.getMainLooper())
    private val refrescar = object : Runnable {
        override fun run() { mostrarPc(); reloj.postDelayed(this, 20_000) }
    }
    @Volatile private var ocupado = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        importador = Importador(this)
        avisos = Avisos(this)
        voz = MediosWhatsApp(this, MediosWhatsApp.VOZ)
        fotos = MediosWhatsApp(this, MediosWhatsApp.FOTOS)

        val m = (16 * resources.displayMetrics.density).toInt()
        val col = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(m, m * 2, m, m) }
        estado = TextView(this).apply { textSize = 22f; gravity = Gravity.CENTER_HORIZONTAL; setPadding(0, 0, 0, m) }
        resumen = TextView(this).apply { textSize = 15f; setPadding(0, 0, 0, m) }
        col.addView(estado); col.addView(resumen)
        fun boton(texto: String, accion: () -> Unit) = col.addView(Button(this).apply { text = texto; setOnClickListener { accion() } })
        clasificar = Button(this).apply { setOnClickListener { startActivity(Intent(context, ClasificarVoces::class.java)) } }
        col.addView(clasificar, 0)
        // Qué hace el PC ahora (lo deja "vigilar" en la bóveda); al tocarlo abre la última grabación
        pc = TextView(this).apply {
            textSize = 15f; setPadding(m / 2, m / 2, m / 2, m)
            setOnClickListener { abrirUltima() }
        }
        col.addView(pc, 1)
        boton("Importar ahora") { importar(esperarMontaje = false) }
        boton("Agregar grabadora (elige su carpeta REC_FILE)") { elegirCarpeta(PEDIR_ORIGEN) }
        boton("Elegir carpeta de destino (la que envía Syncthing)") { elegirCarpeta(PEDIR_DESTINO) }
        boton("Olvidar grabadoras guardadas") { importador.origenes = emptySet(); actualizar("Grabadoras olvidadas.") }
        boton("Avisos: elegir la carpeta de la bóveda (Segundo cerebro)") { elegirCarpeta(PEDIR_BOVEDA) }
        boton("Revisar avisos ahora") { revisarAvisos() }
        boton("Mensajes de WhatsApp y Teams: dar acceso a notificaciones") { activarMensajes() }
        boton("Notas de voz de WhatsApp: elegir su carpeta (WhatsApp Voice Notes)") { elegirCarpeta(PEDIR_VOZ, MediosWhatsApp.VOZ.inicial) }
        boton("Fotos de WhatsApp: elegir su carpeta (WhatsApp Images)") { elegirCarpeta(PEDIR_FOTOS, MediosWhatsApp.FOTOS.inicial) }
        boton("Chats de WhatsApp con fotos y videos") { elegirChatsConArchivos() }
        boton("Copiar notas de voz y fotos ahora") { copiarVoz() }
        setContentView(ScrollView(this).apply { addView(col) })

        actualizar(null)
        if (avisos.boveda != null) {
            Avisos.programar(this)
            pedirPermisoNotificaciones()
        }
        if (voz.carpeta != null || fotos.carpeta != null) MediosWhatsApp.programar(this)
        manejar(intent)
    }

    private fun copiarVoz() {
        if ((voz.carpeta == null && fotos.carpeta == null) || importador.destino == null) {
            actualizar("Primero elige la carpeta de destino y la de notas de voz o fotos de WhatsApp.")
            return
        }
        thread {
            val texto = try {
                val n = voz.copiar()
                val f = fotos.copiar()
                if (n == 0 && f == 0) "No hay notas de voz ni fotos nuevas."
                else "✅ $n nota(s) de voz y $f foto(s) copiadas: el PC las pone en sus chats."
            } catch (e: Exception) {
                "⚠️ No pude copiar de WhatsApp: ${e.message ?: e}"
            }
            runOnUiThread { actualizar(texto) }
        }
    }

    private fun pedirPermisoNotificaciones() {
        if (Build.VERSION.SDK_INT >= 33 &&
            checkSelfPermission(PERMISO_AVISOS) != android.content.pm.PackageManager.PERMISSION_GRANTED
        ) {
            requestPermissions(arrayOf(PERMISO_AVISOS), PEDIR_PERMISO)
        }
    }

    private fun revisarAvisos() {
        if (avisos.boveda == null) {
            actualizar("Primero elige la carpeta de la bóveda (la que Syncthing sincroniza con el PC).")
            return
        }
        thread {
            val texto = try {
                val n = avisos.revisar()
                if (n == 0) "No hay avisos nuevos." else "🔔 $n aviso(s) nuevo(s)."
            } catch (e: Exception) {
                "⚠️ No pude leer los avisos: ${e.message ?: e}"
            }
            runOnUiThread { actualizar(texto) }
        }
    }

    override fun onResume() {
        super.onResume()
        reloj.post(refrescar)
        if (::resumen.isInitialized) actualizar(estado.text?.toString())
        clasificar.text = "🗣️ Clasificar voces"
        thread {
            val n = runCatching { Voces(this).pendientes().size }.getOrDefault(0)
            if (n > 0) runOnUiThread { clasificar.text = "🗣️ Clasificar voces ($n)" }
        }
    }

    override fun onPause() {
        super.onPause()
        reloj.removeCallbacks(refrescar)
    }

    private var ultimaNota = ""

    private fun mostrarPc() {
        thread {
            val linea = runCatching { EstadoPc(this).leer() }.getOrNull()
            runOnUiThread {
                pc.visibility = if (linea == null) android.view.View.GONE else android.view.View.VISIBLE
                pc.text = linea?.texto.orEmpty()
                ultimaNota = linea?.nota.orEmpty()
            }
        }
    }

    private fun abrirUltima() {
        if (ultimaNota.isEmpty()) return
        val uri = Uri.parse("obsidian://open?vault=${Uri.encode(avisos.nombreBoveda())}&file=${Uri.encode(ultimaNota)}")
        runCatching { startActivity(Intent(Intent.ACTION_VIEW, uri)) }
    }

    private fun elegirChatsConArchivos() {
        val chats = ChatsConArchivos.todos(this)
        if (chats.isEmpty()) {
            actualizar("Aún no hay chats: aparecen cuando te llega un mensaje de WhatsApp (con el acceso a " +
                "notificaciones activo) o cuando exportas un chat.")
            return
        }
        val marcados = chats.map { it.second }.toBooleanArray()
        android.app.AlertDialog.Builder(this)
            .setTitle("Guardar fotos, videos y documentos de:")
            .setMultiChoiceItems(chats.map { it.first }.toTypedArray(), marcados) { _, i, si -> marcados[i] = si }
            .setPositiveButton("Guardar") { _, _ ->
                thread { chats.forEachIndexed { i, (chat, si) -> if (si != marcados[i]) ChatsConArchivos.elegir(this, chat, marcados[i]) } }
                val n = marcados.count { it }
                actualizar("Listo: se guardan las fotos de $n chat(s)." +
                    if (fotos.carpeta == null) " Elige también la carpeta WhatsApp Images." else "")
            }
            .setNegativeButton("Cancelar", null)
            .show()
    }

    private fun activarMensajes() {
        if (importador.destino == null) {
            actualizar("Primero elige la carpeta de destino: ahí se guardan los mensajes para el PC.")
            return
        }
        if (CapturaMensajes.activa(this)) {
            actualizar("✅ Los mensajes de WhatsApp y Teams ya se están guardando.")
            return
        }
        actualizar(
            "Activa \"Grabadora\" en la lista de acceso a notificaciones.\n\n" +
                "Si Android dice que es un ajuste restringido: Ajustes → Apps → Grabadora → ⋮ → " +
                "\"Permitir ajustes restringidos\", y vuelve a intentarlo."
        )
        startActivity(Intent(android.provider.Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        manejar(intent)
    }

    private fun manejar(intent: Intent?) {
        if (intent?.action == UsbManager.ACTION_USB_DEVICE_ATTACHED) importar(esperarMontaje = true)
    }

    private fun elegirCarpeta(codigo: Int, inicial: Uri? = null) {
        val pedir = Intent(Intent.ACTION_OPEN_DOCUMENT_TREE).addFlags(
            Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION or
                Intent.FLAG_GRANT_PERSISTABLE_URI_PERMISSION
        )
        if (inicial != null) pedir.putExtra(DocumentsContract.EXTRA_INITIAL_URI, inicial)
        startActivityForResult(pedir, codigo)
    }

    @Deprecated("API de Activity sin AndroidX")
    override fun onActivityResult(codigo: Int, resultado: Int, datos: Intent?) {
        super.onActivityResult(codigo, resultado, datos)
        val uri: Uri = datos?.data ?: return
        if (resultado != RESULT_OK) return
        if (codigo == PEDIR_BOVEDA) {
            contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
            avisos.boveda = uri.toString()
            Avisos.programar(this)
            pedirPermisoNotificaciones()
            thread {
                val hay = runCatching { avisos.revisar(); avisos.leer().isNotEmpty() }.getOrDefault(false)
                runOnUiThread {
                    actualizar(
                        if (hay) "🔔 Avisos activados: te llegará una notificación con cada novedad."
                        else "Bóveda guardada. Aún no hay avisos del PC: llegarán con la próxima grabación."
                    )
                }
            }
            return
        }
        if (codigo == PEDIR_FOTOS) {
            if (!fotos.esLaCarpeta(uri)) {
                actualizar(
                    "⚠️ Esa no es la carpeta de fotos. Elige Android → media → com.whatsapp → WhatsApp → " +
                        "Media → WhatsApp Images y toca \"Usar esta carpeta\"."
                )
                return
            }
            contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
            fotos.carpeta = uri.toString()
            MediosWhatsApp.programar(this)
            thread { ChatsConArchivos.publicar(this) }
            actualizar(
                if (ChatsConArchivos.todos(this).none { it.second }) "Carpeta guardada. Ahora toca \"Chats de WhatsApp con fotos y videos\" y elige los chats."
                else "📷 Listo: cada 15 minutos se copian las fotos nuevas de los chats elegidos."
            )
            return
        }
        if (codigo == PEDIR_VOZ) {
            if (!voz.esLaCarpeta(uri)) {
                actualizar(
                    "⚠️ Esa no es la carpeta de notas de voz. Elige Android → media → com.whatsapp → WhatsApp → " +
                        "Media → WhatsApp Voice Notes (la carpeta entera, no una semana) y toca \"Usar esta carpeta\"."
                )
                return
            }
            contentResolver.takePersistableUriPermission(uri, Intent.FLAG_GRANT_READ_URI_PERMISSION)
            voz.carpeta = uri.toString()
            MediosWhatsApp.programar(this)
            copiarVoz()
            return
        }
        // El destino tiene que estar en el celular, no en la grabadora (y al revés)
        val otros = if (codigo == PEDIR_DESTINO) importador.origenes else setOfNotNull(importador.destino)
        if (otros.any { volumen(Uri.parse(it)) == volumen(uri) }) {
            actualizar(
                if (codigo == PEDIR_DESTINO) "⚠️ Esa carpeta está en la grabadora. Elige una carpeta del celular que Syncthing envíe al PC."
                else "⚠️ Esa carpeta está en el mismo lugar que el destino. Elige la carpeta REC_FILE de la grabadora."
            )
            return
        }
        // Escritura también en la grabadora: hace falta para borrar lo copiado hace más de una semana
        val permisos = Intent.FLAG_GRANT_READ_URI_PERMISSION or Intent.FLAG_GRANT_WRITE_URI_PERMISSION
        contentResolver.takePersistableUriPermission(uri, permisos)
        if (codigo == PEDIR_DESTINO) {
            importador.destino = uri.toString()
            actualizar("Destino guardado.")
        } else {
            importador.origenes = importador.origenes + uri.toString()
            val n = runCatching { importador.audios(uri.toString()).size }.getOrDefault(0)
            actualizar("Grabadora guardada: $n grabación(es) en REC_FILE.")
        }
    }

    private fun importar(esperarMontaje: Boolean) {
        if (ocupado) return
        if (importador.origenes.isEmpty() || importador.destino == null) {
            actualizar("Primero agrega la grabadora y elige la carpeta de destino.")
            return
        }
        ocupado = true
        estado.text = "Buscando la grabadora..."
        thread {
            // Al conectarla, Android tarda unos segundos en montar su memoria
            if (esperarMontaje) {
                val limite = System.currentTimeMillis() + 40_000
                while (System.currentTimeMillis() < limite && importador.origenes.none { importador.disponible(it) }) {
                    Thread.sleep(1000)
                }
            }
            val r = try {
                importador.importar { msg -> runOnUiThread { estado.text = msg } }
            } catch (e: Exception) {
                Importador.Resultado(emptyList(), 0, e.message ?: e.toString(), 0)
            }
            runOnUiThread {
                ocupado = false
                val texto = when {
                    r.error != null -> "⚠️ ${r.error}"
                    r.sinConectar == importador.origenes.size -> "No encuentro la grabadora. ¿Está conectada?"
                    r.copiados.isEmpty() -> "No hay grabaciones nuevas.\nYa puedes desconectar la grabadora."
                    else -> "✅ ${r.copiados.size} grabación(es) copiada(s).\nYa puedes desconectar la grabadora."
                }
                val lista = r.copiados.joinToString("\n") { "• $it" }
                var extra = ""
                if (r.borrados > 0) extra += "\n\n🧹 Se borraron de la grabadora ${r.borrados} grabación(es) de hace más de ${Importador.DIAS_BORRAR} días (ya estaban copiadas)."
                if (r.sinPermisoBorrar) extra += "\n\n⚠️ Para borrar de la grabadora lo antiguo, vuelve a tocar \"Agregar grabadora\" y elige otra vez su carpeta REC_FILE."
                actualizar((if (lista.isEmpty()) texto else "$texto\n\n$lista") + extra)
            }
        }
    }

    private fun actualizar(mensaje: String?) {
        estado.text = mensaje ?: "Conecta la grabadora para copiar sus grabaciones."
        val destino = importador.destino?.let { nombreCorto(Uri.parse(it)) } ?: "(sin elegir)"
        val boveda = avisos.boveda?.let { nombreCorto(Uri.parse(it)) } ?: "(sin elegir: sin avisos)"
        val mensajes = if (CapturaMensajes.activa(this)) "sí" else "no (toca el botón de WhatsApp y Teams)"
        val notasVoz = if (voz.carpeta != null) "sí, cada 15 minutos" else "no (elige su carpeta)"
        val elegidos = ChatsConArchivos.todos(this).count { it.second }
        val fotosWa = if (fotos.carpeta != null) "de $elegidos chat(s) elegido(s)" else "no (elige su carpeta)"
        resumen.text = "Grabadoras guardadas: ${importador.origenes.size}\nDestino: $destino\nBóveda (avisos): $boveda\n" +
            "Mensajes de WhatsApp y Teams: $mensajes\nNotas de voz de WhatsApp: $notasVoz\nFotos de WhatsApp: $fotosWa\n\n" +
            "Las grabaciones se copian al destino; Syncthing las envía al PC y allá se transcriben. " +
            "Lo copiado hace más de ${Importador.DIAS_BORRAR} días se borra de la grabadora.\n\n" +
            "Chats completos: en WhatsApp, abre el chat → ⋮ → Más → Exportar chat → Incluir archivos (para transcribir sus audios) → Segundo cerebro."
    }

    private fun nombreCorto(arbol: Uri): String {
        val id = DocumentsContract.getTreeDocumentId(arbol)
        val lugar = if (id.startsWith("primary:")) "Celular" else "Otra memoria"
        return "$lugar / ${id.substringAfter(':')}"
    }

    /** Memoria a la que pertenece la carpeta: "primary" (celular) o el número de la grabadora/microSD. */
    private fun volumen(arbol: Uri): String = DocumentsContract.getTreeDocumentId(arbol).substringBefore(':')

    companion object {
        private const val PEDIR_ORIGEN = 1
        private const val PEDIR_DESTINO = 2
        private const val PEDIR_BOVEDA = 3
        private const val PEDIR_PERMISO = 4
        private const val PEDIR_VOZ = 5
        private const val PEDIR_FOTOS = 6
        private const val PERMISO_AVISOS = "android.permission.POST_NOTIFICATIONS"
    }
}
