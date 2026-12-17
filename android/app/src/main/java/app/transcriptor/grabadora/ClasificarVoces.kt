package app.transcriptor.grabadora

import android.app.Activity
import android.content.Context
import android.media.MediaPlayer
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.widget.Button
import android.widget.EditText
import android.widget.GridLayout
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.ScrollView
import android.widget.SeekBar
import android.widget.TextView
import org.json.JSONObject
import java.util.concurrent.Executors
import kotlin.concurrent.thread

/**
 * Voces por clasificar. El PC deja la lista en `<bóveda>/.avisos/voces.json` (con los audios en
 * `Voces/`) y la app responde en `<destino>/voces/respuestas.json`, que solo escribe ella: así
 * Syncthing nunca crea copias en conflicto.
 */
class Voces(private val context: Context) {
    private val prefs = context.getSharedPreferences("voces", Context.MODE_PRIVATE)
    private val avisos = Avisos(context)

    data class Voz(
        val id: String, val grabacion: String, val detalle: String, val sugerencia: String,
        val similitud: Int, val audio: String, val frases: List<String>,
    )

    class Lista(val personas: List<String>, val voces: List<Voz>)

    fun leer(): Lista {
        val uri = avisos.documento(".avisos/voces.json") ?: return Lista(emptyList(), emptyList())
        val d = JSONObject(context.contentResolver.openInputStream(uri)!!.use { it.readBytes().toString(Charsets.UTF_8) })
        val personas = d.getJSONArray("personas")
        val voces = d.getJSONArray("voces")
        return Lista(
            (0 until personas.length()).map { personas.getString(it) },
            (0 until voces.length()).map { i ->
                val v = voces.getJSONObject(i)
                val frases = v.getJSONArray("frases")
                Voz(
                    v.getString("id"), v.getString("grabacion"),
                    "Habló ${v.getString("hablando")} en ${v.getInt("intervenciones")} intervención(es)",
                    v.optString("sugerencia"), v.optInt("similitud"), v.optString("audio"),
                    (0 until frases.length()).map { j -> frases.getJSONObject(j).let { "[${it.getString("cuando")}] ${it.getString("texto")}" } },
                )
            },
        )
    }

    /** Las que faltan: lo ya respondido puede seguir en la lista hasta que el PC lo aplique. */
    fun pendientes(lista: Lista = leer()): List<Voz> = respuestas().let { r -> lista.voces.filter { !r.has(it.id) } }

    fun audio(voz: Voz): Uri? = if (voz.audio.isEmpty()) null else avisos.documento(voz.audio)

    private fun respuestas() = JSONObject(prefs.getString("respuestas", "{}")!!)

    fun respuesta(id: String): String? = respuestas().optJSONObject(id)?.getString("nombre")

    /** Guarda la respuesta ("-" = descartar) en el celular; `publicar` la envía al PC. */
    fun responder(id: String, nombre: String) {
        val ahora = System.currentTimeMillis()
        val r = respuestas()
        // Las de hace meses ya se aplicaron
        r.keys().asSequence().toList().filter { r.getJSONObject(it).getLong("ts") < ahora - DIAS * 86_400_000L }.forEach(r::remove)
        r.put(id, JSONObject().put("nombre", nombre).put("ts", ahora))
        prefs.edit().putString("respuestas", r.toString()).commit()
    }

    fun publicar() {
        if (respuestas().length() == 0) return
        val json = JSONObject().put("respuestas", respuestas()).toString().toByteArray(Charsets.UTF_8)
        context.contentResolver.openOutputStream(Buzon(context).archivo("voces", "respuestas.json", "application/json"), "wt")!!
            .use { it.write(json) }
    }

    companion object {
        const val DESCARTAR = "-"
        private const val DIAS = 90
    }
}

/** Una voz por pantalla: suena sola, se elige quién es (o se descarta) y pasa a la siguiente. */
class ClasificarVoces : Activity() {
    private lateinit var voces: Voces
    private var personas = mutableListOf<String>()
    private var lista: List<Voces.Voz> = emptyList()
    private var i = 0

    private val escritor = Executors.newSingleThreadExecutor()
    private val reloj = Handler(Looper.getMainLooper())
    private var reproductor: MediaPlayer? = null

    private lateinit var progreso: TextView
    private lateinit var barra: ProgressBar
    private lateinit var titulo: TextView
    private lateinit var detalle: TextView
    private lateinit var sonar: Button
    private lateinit var posicion: SeekBar
    private lateinit var sugerida: Button
    private lateinit var nombres: GridLayout
    private lateinit var otro: EditText
    private lateinit var anterior: Button
    private lateinit var siguiente: Button
    private lateinit var tarjeta: View
    private lateinit var aviso: TextView
    private lateinit var repasar: Button
    private lateinit var fin: View

    private fun dp(n: Int) = (n * resources.displayMetrics.density).toInt()

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        title = "Clasificar voces"
        voces = Voces(this)
        setContentView(LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            armarTarjeta().also { tarjeta = it; addView(it, LinearLayout.LayoutParams(-1, -1)) }
            armarFin().also { fin = it; addView(it, LinearLayout.LayoutParams(-1, -1)) }
        })
        mensaje("Buscando voces...")
        cargar()
    }

    private fun armarTarjeta() = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        isFocusableInTouchMode = true  // para que "Otro nombre" no abra el teclado sin tocarlo
        setPadding(dp(16), dp(12), dp(16), dp(12))
        progreso = TextView(context).apply { textSize = 14f }
        barra = ProgressBar(context, null, android.R.attr.progressBarStyleHorizontal)
        titulo = TextView(context).apply { textSize = 16f; maxLines = 2; ellipsize = android.text.TextUtils.TruncateAt.END; setPadding(0, dp(8), 0, 0) }
        detalle = TextView(context).apply { textSize = 15f; setPadding(0, dp(4), 0, dp(4)) }
        addView(progreso); addView(barra, LinearLayout.LayoutParams(-1, -2)); addView(titulo)
        addView(LinearLayout(context).apply {
            gravity = Gravity.CENTER_VERTICAL
            sonar = Button(context).apply { textSize = 18f; setOnClickListener { alternar() } }
            posicion = SeekBar(context).apply {
                setOnSeekBarChangeListener(object : SeekBar.OnSeekBarChangeListener {
                    override fun onProgressChanged(s: SeekBar, valor: Int, delUsuario: Boolean) {
                        if (delUsuario) reproductor?.seekTo(valor)
                    }
                    override fun onStartTrackingTouch(s: SeekBar) {}
                    override fun onStopTrackingTouch(s: SeekBar) {}
                })
            }
            addView(sonar, LinearLayout.LayoutParams(dp(130), dp(56)))
            addView(posicion, LinearLayout.LayoutParams(0, -2, 1f))
        })
        // Lo único que se desliza es el centro: los botones no se mueven de su sitio
        addView(ScrollView(context).apply {
            addView(LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                sugerida = Button(context).apply { isAllCaps = false; textSize = 17f }
                nombres = GridLayout(context).apply { columnCount = 2 }
                addView(detalle)
                addView(sugerida, LinearLayout.LayoutParams(-1, -2))
                addView(nombres, LinearLayout.LayoutParams(-1, -2))
            })
        }, LinearLayout.LayoutParams(-1, 0, 1f))
        addView(LinearLayout(context).apply {
            otro = EditText(context).apply {
                hint = "Otro nombre"
                inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_FLAG_CAP_WORDS
                imeOptions = EditorInfo.IME_ACTION_DONE
                setOnEditorActionListener { _, _, _ -> guardarOtro(); true }
            }
            addView(otro, LinearLayout.LayoutParams(0, -2, 1f))
            addView(boton("Guardar") { guardarOtro() })
        })
        addView(boton("🗑️ Descartar (TV, ruido)") { responder(Voces.DESCARTAR) }, LinearLayout.LayoutParams(-1, -2))
        addView(LinearLayout(context).apply {
            anterior = boton("◀ Anterior") { mostrar(i - 1) }
            siguiente = boton("Siguiente ▶") { mostrar(i + 1) }
            addView(anterior, LinearLayout.LayoutParams(0, dp(56), 1f))
            addView(siguiente, LinearLayout.LayoutParams(0, dp(56), 1f))
        })
    }

    private fun armarFin() = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        gravity = Gravity.CENTER
        setPadding(dp(24), dp(24), dp(24), dp(24))
        aviso = TextView(context).apply { textSize = 20f; gravity = Gravity.CENTER; setPadding(0, 0, 0, dp(16)) }
        repasar = boton("Clasificar las que salté") { lista = lista.filter { voces.respuesta(it.id) == null }; mostrar(0) }
        addView(aviso); addView(repasar); addView(boton("Cerrar") { finish() })
    }

    private fun boton(texto: String, accion: () -> Unit) =
        Button(this).apply { text = texto; isAllCaps = false; setOnClickListener { accion() } }

    private fun cargar() = thread {
        val r = runCatching {
            val todas = voces.leer()
            todas.personas to voces.pendientes(todas)
        }
        val falta = when {
            Avisos(this).boveda == null -> "Primero elige la carpeta de la bóveda en la pantalla principal."
            !Buzon(this).listo -> "Primero elige la carpeta de destino en la pantalla principal."
            else -> null
        }
        runOnUiThread {
            if (isDestroyed) return@runOnUiThread
            r.onSuccess { (p, v) -> personas = p.toMutableList(); lista = v }
            when {
                falta != null -> mensaje(falta)
                r.isFailure -> mensaje("⚠️ No pude leer las voces: ${r.exceptionOrNull()?.message}")
                lista.isEmpty() -> mensaje("✅ No hay voces por clasificar.")
                else -> mostrar(0)
            }
        }
        // Por si la última vez no se alcanzó a enviar algo
        if (falta == null) enviar()
    }

    private fun mensaje(texto: String, saltadas: Boolean = false) {
        callar()
        aviso.text = texto
        repasar.visibility = if (saltadas) View.VISIBLE else View.GONE
        tarjeta.visibility = View.GONE
        fin.visibility = View.VISIBLE
    }

    private fun mostrar(n: Int) {
        callar()
        ocultarTeclado()
        if (n >= lista.size) {
            val faltan = lista.count { voces.respuesta(it.id) == null }
            mensaje(
                "✅ ¡Terminaste!\n\nEl PC actualiza las grabaciones cuando Syncthing le lleve los cambios." +
                    if (faltan > 0) "\n\nSaltaste $faltan voz(ces)." else "",
                saltadas = faltan > 0,
            )
            return
        }
        i = n.coerceAtLeast(0)
        val v = lista[i]
        val puesto = voces.respuesta(v.id)
        tarjeta.visibility = View.VISIBLE
        fin.visibility = View.GONE
        progreso.text = "Voz ${i + 1} de ${lista.size}" + when (puesto) {
            null -> ""
            Voces.DESCARTAR -> " · descartada"
            else -> " · es $puesto"
        }
        barra.max = lista.size
        barra.progress = i + 1
        titulo.text = v.grabacion
        detalle.text = (listOf(v.detalle) + v.frases.map { "“$it”" }).joinToString("\n")
        sugerida.visibility = if (v.sugerencia.isEmpty()) View.GONE else View.VISIBLE
        sugerida.text = "✅ Sí, es ${v.sugerencia} (${v.similitud} %)"
        sugerida.setOnClickListener { responder(v.sugerencia) }
        nombres.removeAllViews()
        for (p in personas) {
            nombres.addView(boton(p) { responder(p) }, GridLayout.LayoutParams().apply {
                width = 0
                columnSpec = GridLayout.spec(GridLayout.UNDEFINED, 1f)
            })
        }
        otro.setText("")
        anterior.isEnabled = i > 0
        siguiente.text = if (puesto == null) "Saltar ▶" else "Siguiente ▶"
        preparar(v)
    }

    private fun guardarOtro() {
        val nombre = otro.text.toString().trim()
        if (nombre.isEmpty()) return
        if (nombre != Voces.DESCARTAR && personas.none { it.equals(nombre, ignoreCase = true) }) personas.add(0, nombre)
        responder(nombre)
    }

    private fun responder(nombre: String) {
        voces.responder(lista[i].id, nombre)
        enviar()
        mostrar(i + 1)
    }

    private fun enviar() {
        if (escritor.isShutdown) return
        escritor.execute {
            runCatching { voces.publicar() }.onFailure { e ->
                runOnUiThread {
                    android.widget.Toast.makeText(this, "⚠️ No pude enviar al PC: ${e.message}", android.widget.Toast.LENGTH_LONG).show()
                }
            }
        }
    }

    // --- audio ---
    private fun preparar(v: Voces.Voz) {
        sonar.text = "..."
        sonar.isEnabled = false
        posicion.progress = 0
        thread {
            val mp = MediaPlayer()
            val listo = runCatching {
                mp.setDataSource(this, voces.audio(v) ?: throw IllegalStateException("sin audio"))
                mp.prepare()
            }.isSuccess
            runOnUiThread {
                // Pudo pasar a otra voz (o cerrar) mientras cargaba
                if (!listo || isDestroyed || fin.visibility == View.VISIBLE || lista.getOrNull(i)?.id != v.id || reproductor != null) {
                    mp.release()
                    if (!listo && lista.getOrNull(i)?.id == v.id) sonar.text = "Sin audio"
                    return@runOnUiThread
                }
                reproductor = mp
                posicion.max = mp.duration
                sonar.isEnabled = true
                mp.setOnCompletionListener { sonar.text = "▶ Repetir"; posicion.progress = 0 }
                if (hasWindowFocus()) alternar() else sonar.text = "▶ Oír"
            }
        }
    }

    private fun alternar() {
        val mp = reproductor ?: return
        if (mp.isPlaying) {
            mp.pause()
            sonar.text = "▶ Oír"
        } else {
            mp.start()
            sonar.text = "⏸ Pausa"
            avanzar()
        }
    }

    private fun avanzar() {
        reloj.removeCallbacksAndMessages(null)
        val mp = reproductor ?: return
        if (!mp.isPlaying) return
        posicion.progress = mp.currentPosition
        reloj.postDelayed(::avanzar, 100)
    }

    private fun callar() {
        reloj.removeCallbacksAndMessages(null)
        reproductor?.release()
        reproductor = null
    }

    private fun ocultarTeclado() {
        tarjeta.requestFocus()
        getSystemService(InputMethodManager::class.java).hideSoftInputFromWindow(otro.windowToken, 0)
    }

    override fun onPause() {
        super.onPause()
        if (reproductor?.isPlaying == true) alternar()
    }

    override fun onDestroy() {
        super.onDestroy()
        callar()
        escritor.shutdown()  // termina de enviar lo pendiente
    }
}
