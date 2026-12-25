# Transcriptor

Convierte las grabaciones de tu grabadora en:

- `transcripcion.txt` / `.srt` / `.json`: el texto completo con marcas de tiempo
- `resumen.md`: título, resumen, puntos clave, decisiones, tareas y preguntas abiertas
- `mapa.html`: mapa conceptual (ábrelo en el navegador; también se ve dentro de `resumen.md` en Obsidian)
- Opcional: una nota en tu **segundo cerebro** de Obsidian, enlazada a personas y temas

La transcripción se hace **en tu PC** (gratis y privada) con Whisper. El resumen y el mapa conceptual los hace:

- **Claude** (por defecto): la mejor calidad. Solo se envía el *texto* de la transcripción y cuesta unos centavos por hora de audio.
- **Ollama** (opcional): un modelo de IA que corre en tu PC. **Nada sale de tu equipo**, pero los resúmenes salen algo peores y tardan más.

```
entrada/reunion.mp3  →  salida/2026-12-06_1030_reunion/
                           ├─ transcripcion.txt / .srt / .json
                           ├─ resumen.md
                           └─ mapa.html
```

## Instalación (Windows, en la Legion Go o en la ASUS)

1. Instala Python 3.11 o superior desde python.org (marca "Add to PATH").
2. En la carpeta del proyecto:

   ```powershell
   python -m venv .venv
   .venv\Scripts\activate
   pip install -r requirements.txt
   copy config.example.yaml config.yaml
   ```

3. Edita `config.yaml`: pon las rutas de `carpeta_entrada` y `carpeta_salida`.
4. Credenciales de Claude: inicia sesión con `ant auth login` (CLI de Anthropic) o crea una API key en https://platform.claude.com y define la variable:

   ```powershell
   setx ANTHROPIC_API_KEY "tu-clave"
   ```

La primera vez se descarga el modelo de Whisper (~1.6 GB para `large-v3-turbo`).

## Uso

```powershell
# Probar rápido con un modelo pequeño
python -m transcriptor --modelo small procesar "C:\Grabaciones\prueba.mp3"

# Procesar uno o varios archivos
python -m transcriptor procesar clase1.mp3 clase2.m4a

# Solo transcribir, sin resumen
python -m transcriptor procesar reunion.mp3 --sin-resumen

# Modo automático: procesa todo lo que llegue a la carpeta de entrada
python -m transcriptor vigilar

# Reunión confidencial: resumen 100 % local con Ollama
python -m transcriptor --resumen-local procesar confidencial.mp3
```

- Si el resumen falla (por ejemplo, sin internet), la transcripción ya quedó guardada. Al volver a ejecutar, **no se transcribe de nuevo**: solo se genera el resumen que faltó.
- Los archivos que ya se procesaron se registran en `salida/.procesados.json` y no se repiten.
- En `resumen.contexto` puedes dar pistas, por ejemplo: `"Son clases de derecho laboral"`. Así mejoran los resúmenes y la corrección de términos técnicos.

## Importar desde la grabadora (Sony ICD-PX470)

Con `python -m transcriptor vigilar` corriendo, **conecta la grabadora al PC** (por su conector USB). La app la reconoce, copia solo las grabaciones nuevas a `entrada\grabadora\` y las transcribe y resume. Cuando veas *"Ya puedes desconectar la grabadora"*, la puedes quitar.

- Solo copia lo que está en la carpeta `REC_FILE` (tus grabaciones), no la música.
- Conserva la fecha de la grabación, así que la carpeta de salida queda con la fecha real.
- Lo que ya copió no lo vuelve a copiar (`salida\.importados.json`). Si se desconecta a mitad de la copia, lo que faltó se copia la próxima vez.
- Por defecto **no borra nada** de la grabadora. Si quieres que la vacíe sola, pon `grabadora.borrar_tras_copiar: true`: solo borra lo que copió y verificó byte a byte. Con `grabadora.borrar_tras_dias: 7` deja una semana de margen: al conectarla, borra lo que ya se copió en una conexión anterior y tiene más de 7 días. La app de Android hace lo mismo a los 7 días; desde la versión 0.5 pide también permiso de escritura sobre la grabadora, así que hay que volver a tocar "Agregar grabadora".

### Mantener limpio: archivar lo ya procesado

Con `limpieza.archivar_tras_dias: 7`, los audios ya procesados que llevan 7 días en la carpeta de entrada pasan a `C:\Grabaciones\audios`, o a la carpeta que indique `limpieza.carpeta_archivo`. Ahí se conservan, para volver a escucharlos o reprocesarlos.

Como la carpeta del celular es una carpeta de Syncthing, al salir de la entrada también **se borran del celular**. Para eso, la carpeta del celular tiene que estar como "Enviar y recibir" en Syncthing-Fork.

Lo que aún no se ha procesado nunca se mueve. Para las copias que hace la app de Android, los 7 días se cuentan desde la copia, no desde la grabación.

```powershell
python -m transcriptor importar                 # una sola vez, sin dejar "vigilar" corriendo
python -m transcriptor importar --solo-copiar   # copiar sin transcribir
python -m transcriptor importar "D:\Audios"     # copiar y procesar los audios nuevos de otra carpeta
python -m transcriptor importar --unidades      # ver las unidades conectadas y su etiqueta
```

La reconoce por el nombre del dispositivo USB (`SONY IC RECORDER`), así que funciona aunque Windows le asigne otra letra. Copia tanto de la memoria interna (`REC_FILE`) como de la microSD (`PRIVATE\SONY\REC_FILE`). Si no la reconoce, conéctala, ejecuta `importar --unidades` y pon en `grabadora.nombres` de `config.yaml` el dispositivo o la etiqueta que aparezca.

## Grabar desde el celular (Android)

Para cuando no tienes la grabadora a mano, no hace falta una app propia:

1. Instala una app de grabación que guarde en una carpeta del teléfono (p. ej. la grabadora del sistema o *Easy Voice Recorder*). Usa M4A/AAC o MP3; con 64–128 kbps es suficiente para Whisper.
2. Instala **Syncthing** en el celular y en el PC, y sincroniza la carpeta de grabaciones del celular con una subcarpeta de `carpeta_entrada` (p. ej. `entrada\celular`). En el celular, ponla como *"Solo enviar"*.
3. Con `vigilar` corriendo, cada grabación que termines llega al PC y se procesa sola.

## App de Android: grabadora por OTG

La app (`android/`) copia las grabaciones de la Sony al celular cuando la conectas con un adaptador OTG. Syncthing las envía al PC y aquí se procesan solas.

1. Compila e instala el APK:

   ```powershell
   cd android
   .\gradlew.bat assembleDebug    # requiere JDK 17 y el SDK de Android (local.properties: sdk.dir=...)
   ```

   El APK queda en `android\app\build\outputs\apk\debug\`. Pásalo al celular y ábrelo.
2. En la app (una sola vez): **Elegir carpeta de destino**, una carpeta del celular que Syncthing envíe al PC. Luego conecta la grabadora, toca **Agregar grabadora** y elige su carpeta `REC_FILE` (y la de la microSD, en `PRIVATE/SONY/REC_FILE`, si la usas).
3. Al conectar la grabadora, Android ofrece abrir la app (marca *Usar siempre*). La app copia lo nuevo y avisa cuándo desconectar.

Android no conserva la fecha original al copiar, así que el PC toma la fecha del nombre del archivo de Sony (`261206_2102` = 6 dic 2026, 21:02). Si una grabación llega por el celular y también por el USB del PC, se procesa una sola vez.

### Avisos en el celular

La app muestra una notificación cuando:
- una grabación ya está resumida (y dice si tiene voces por nombrar);
- tu pregunta tiene respuesta;
- sale el resumen de la semana.

Al tocar la notificación se abre la nota en Obsidian. Nada pasa por internet: el PC deja los avisos en `<bóveda>/.avisos/avisos.json`, Syncthing los lleva al celular y la app los revisa cada 15 minutos.

Para activarlos, en la app toca **Avisos: elegir la carpeta de la bóveda** y elige la carpeta del celular donde Syncthing sincroniza la bóveda. Después acepta el permiso de notificaciones. Para probar, ejecuta en el PC `python -m transcriptor avisar` y luego toca **Revisar avisos ahora** en el celular.

**Alertas.** También llega un aviso ⚠️ cuando algo falla:
- una grabación no se pudo procesar;
- Claude rechaza la clave de la API o se acabó el saldo;
- pasan 2 días sin un respaldo bueno;
- quedan menos de 5 GB libres en el PC.

Cada problema avisa como mucho una vez al día. Cuando se arregla, llega un aviso ✅. Si el PC está apagado o Syncthing desconectado, no llega nada: los avisos dependen de los dos.

### Mensajes de WhatsApp y Teams

La app guarda los mensajes de WhatsApp y Teams en la carpeta de destino, y Syncthing los envía al PC. Allá quedan en la bóveda como una nota por chat y por día: `Mensajes/WhatsApp/<chat>/<chat> AAAA-MM-DD.md`. Nada pasa por internet ni por WhatsApp Web.

- **Lo que llega, solo:** en la app toca *Mensajes de WhatsApp y Teams: dar acceso a notificaciones* y activa **Grabadora**. Si Android dice que es un *ajuste restringido* (pasa con los APK instalados a mano), ve a Ajustes → Apps → Grabadora → ⋮ → *Permitir ajustes restringidos* y vuelve a intentarlo. Desde ahí se guarda cada mensaje que te llega como notificación. Quedan fuera los que tú envías, los de chats silenciados y las fotos.
- **El historial completo:** en WhatsApp abre el chat → ⋮ → Más → *Exportar chat* → **Segundo cerebro**. Trae todo, incluidos tus mensajes. Si lo vuelves a exportar más adelante, se reemplaza.
- **Las notas de voz:** al exportar, elige *Incluir archivos*. La app guarda solo los audios (no las fotos ni los videos); el PC los transcribe con Whisper, sin resumen, y el texto queda debajo del mensaje (`> 🎤 ...`). Se transcriben cuando no hay grabaciones esperando, y cada audio una sola vez (`salida\.notas_de_voz.json`). No se tratan como grabaciones.
- **Las notas de voz, sin exportar nada:** en la app toca *Notas de voz de WhatsApp: elegir su carpeta*. El selector abre en `Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Voice Notes`: elige esa carpeta entera (no una de sus semanas) y toca *Usar esta carpeta*. Si no abre ahí, búscala en *Android → media → com.whatsapp*. Para WhatsApp Business es `com.whatsapp.w4b/.../WhatsApp Business Voice Notes`. Desde ahí, cada 15 minutos la app copia las notas de voz nuevas a `whatsapp/audios/` (al elegirla, solo las de la última semana) y anota su hora en `whatsapp/audios/notas_de_voz.jsonl`. En el PC, cada audio se pone debajo del aviso *🎤 Mensaje de voz* que llegó en esos mismos 2 minutos, en la nota de ese chat. Si no hubo aviso (las que tú envías, las de chats silenciados) o dos chats enviaron una al mismo tiempo, va a la nota del día **Notas de voz sin chat** (`Mensajes/WhatsApp/Notas de voz sin chat/`). Si después exportas ese chat, el audio queda solo en el chat exportado.
- **Fotos, sin exportar nada:** solo de los chats que elijas. En la app toca *Fotos de WhatsApp: elegir su carpeta* (`Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images`) y luego *Chats de WhatsApp con fotos y videos*, donde aparecen los chats de los que te han llegado mensajes. Cada 15 minutos la app copia a `whatsapp/imagenes/` solo las fotos que llegaron con el aviso *📷 Foto* de un chat elegido: las de los demás chats no salen del celular. En el PC cada foto se pone en ese aviso, en la nota del chat. Quedan fuera las que tú envías y las que WhatsApp no descarga solo.
- **Fotos, videos y documentos al exportar:** la primera vez que exportas un chat con *Incluir archivos*, la app pregunta *«¿Guardar también las fotos, videos y documentos de este chat?»*; lo que respondas queda para ese chat (se cambia con el mismo botón).
- **En Obsidian:** los archivos se copian a `Mensajes/WhatsApp/<chat>/archivos/` y se ven dentro del mensaje (fotos, videos y PDF; el resto como enlace). **Claude describe cada foto** en una o dos frases y transcribe su texto si lo tiene (pantallazos, facturas, tableros), así se encuentran buscando: `> 🖼️ ...`. Cada foto se describe una vez (`salida\.fotos.json`) con Claude Haiku, unos centavos por cada 100 fotos (`mensajes.modelo_fotos` para otro modelo; `describir_fotos: false` para no hacerlo).

- **Teams del trabajo, completo:** el flujo de Power Automate *Segundo cerebro - Chats de Teams* guarda cada mensaje de tus chats (también los tuyos) como un JSON en `OneDrive - <empresa>/SegundoCerebro/Teams`. Con el OneDrive del trabajo sincronizado en el PC, quedan en `Mensajes/Teams/<chat>/`. El nombre del chat se toma del aviso del celular; si no hubo, de quienes escriben. Otra carpeta: `mensajes.teams_carpeta`.

Si un mensaje está en los dos, queda una sola vez. Con `vigilar` corriendo, las notas se actualizan solas cada minuto; para hacerlo ya: `python -m transcriptor mensajes` (con `--sin-audios` no transcribe).

## Segundo cerebro en Obsidian

Cada grabación se vuelve una **nota de Obsidian** enlazada a las **personas** y los **temas** de los que habla. Con el tiempo, las notas se conectan solas: abres la ficha de una persona o un tema y ves todas las grabaciones relacionadas.

```
Segundo cerebro/
├─ Grabaciones/2026-12-06 1151 Primera prueba de grabación de voz.md
├─ Personas/Moisés Rey.md
└─ Temas/Derecho laboral.md
```

1. Instala Obsidian desde https://obsidian.md.
2. En `config.yaml` pon `obsidian.activo: true` y la ruta de `obsidian.boveda`.
3. En Obsidian: *Abrir carpeta como bóveda* y elige esa carpeta.

Cada nota tiene:

- **Propiedades**: fecha, duración, personas y temas (como enlaces) y la ruta de los archivos.
- El resumen, los puntos clave, las tareas y el mapa conceptual (Obsidian dibuja el diagrama Mermaid). La primera mención de cada persona y tema queda enlazada.
- La transcripción completa en un bloque plegable, para que también se pueda buscar.
- Una sección **`## Mis notas`** al final. Lo que escribas ahí **se conserva** si el resumen se regenera (por ejemplo, al etiquetar voces). El resto de la nota se reescribe.

Además, la app mantiene dos tipos de nota que se regeneran solos:

- **`Pendientes.md`**: todas las tareas abiertas. Arriba, **Con fecha**: vencidas, hoy, esta semana y más adelante. Abajo, **Sin fecha**: agrupadas por grabación, de la más reciente a la más antigua.
- **`Diario/AAAA-MM-DD.md`**: una nota por día con sus grabaciones (hora, título, duración) y sus tareas, con enlaces al día anterior y al siguiente.

**Fechas de las tareas.** Claude convierte los plazos que se dicen ("el lunes", "mañana", "fin de mes") en fechas exactas, contando desde el día de la grabación, y las escribe al final de la tarea así: `📅 2026-12-15`. Es el mismo formato del plugin Tasks de Obsidian. Tú también puedes ponerle fecha a cualquier tarea escribiéndole `📅` y la fecha. Cada día a las 7:00 (`obsidian.hora_pendientes`) llega un aviso al celular con lo que vence hoy y lo vencido, y al tocarlo se abre Pendientes.

**Notas de voz personales.** Si la grabación es una sola persona hablando para sí misma (ideas, recordatorios, reflexiones), Claude la marca como nota personal y la resume en primera persona, como una entrada de diario. Si no lo dice, también cuenta como personal una grabación de hasta 20 minutos con una sola voz. Esas notas llevan la propiedad `clase: "nota personal"` y la etiqueta `#nota-de-voz`, y en el diario del día aparecen arriba, en **Notas de voz**, con su resumen completo. Las reuniones y conversaciones siguen en **Grabaciones**. Para clasificar las notas que ya tenías, ejecuta `python -m transcriptor obsidian`.

Si marcas una tarea como hecha (`[x]`) en Pendientes, en el diario o en la grabación, en menos de un minuto queda hecha en la nota de la grabación y sale de Pendientes. También cuentan las casillas que agregues en `## Mis notas` de una grabación. Lo que escribas en `## Mis notas` de Pendientes o del diario se conserva. Si ya tenías una nota diaria escrita a mano, su contenido pasa a `## Mis notas`.

### Fichas de personas y de temas

Cada ficha de `Personas/` se escribe sola cuando esa persona aparece en una grabación nueva. El modelo redacta tres partes, a partir de los resúmenes de sus 30 grabaciones más recientes:

- **En pocas palabras**: quién es para ti.
- **De qué han hablado**: por tema, con enlaces a las grabaciones.
- **Lo último**: la conversación más reciente.

La app agrega:

- **Pendientes con esa persona**: las tareas abiertas que la nombran. Se mantienen al día y se pueden marcar como hechas ahí mismo.
- **Sus grabaciones**.
- Sus temas, en las propiedades.

Cada ficha de `Temas/` se escribe igual, pero solo cuando el tema sale en dos o más grabaciones. Tiene estas partes:

- **En pocas palabras**: de qué se trata y en qué va.
- **Cómo ha ido**: lo que pasó, fecha por fecha, con enlaces.
- **Decisiones**.
- **Preguntas abiertas**.
- **Pendientes del tema**: todas las tareas abiertas de esas grabaciones.
- Sus grabaciones y sus personas.

Lo que escribas en `## Mis notas` se conserva. Si ya habías escrito algo en una ficha, pasa a `## Mis notas`.

```powershell
python -m transcriptor fichas                          # rehacer las que tienen grabaciones nuevas
python -m transcriptor fichas "MAMÁ"                   # rehacer ya una ficha
python -m transcriptor fichas "Herencia y propiedad"   # también sirve con un tema
```

### Resumen semanal

Cada domingo a las 20:00 (`obsidian.hora_cierre_semana`), `vigilar` escribe **`Semanas/AAAA-Wnn.md`** con lo esencial de la semana. El modelo redacta, a partir de los resúmenes de las grabaciones (sin las transcripciones):

- en pocas palabras;
- lo más importante;
- decisiones;
- personas;
- temas;
- qué sigue la próxima semana.

La app agrega:

- los **pendientes abiertos**, que se mantienen al día y se pueden marcar como hechos ahí mismo, igual que en Pendientes;
- la lista de grabaciones por día;
- enlaces a la semana anterior y a la siguiente.

Si después llegan más grabaciones de esa semana (por ejemplo, al importar la grabadora el lunes), el resumen se rehace. Lo que escribas en `## Mis notas` se conserva.

Para generar la semana actual sin esperar al domingo:

```powershell
python -m transcriptor semana               # esta semana
python -m transcriptor semana 2026-12-01    # la semana de ese día
```

### Preguntarle al segundo cerebro

En la nota **`Preguntas.md`** escribe tu pregunta después de `Pregunta:`, por ejemplo *"¿Qué quedamos con Juan sobre el presupuesto?"*, y deja de escribir. Unos 30 segundos después de que la nota deja de cambiar, `vigilar` la responde debajo, en `## Respuestas`. Funciona también desde el celular si la bóveda está sincronizada.

Para responder, el modelo primero elige las grabaciones relevantes a partir de un catálogo con su fecha, sus personas, sus temas y su resumen. Después lee esas notas completas, con la transcripción, y responde con enlaces `[[...]]` a las grabaciones de donde salió cada dato. Usa el mismo motor que los resúmenes: Claude u Ollama.

Desde la terminal:

```powershell
python -m transcriptor preguntar "¿Qué tareas quedaron pendientes esta semana?"
```

Claude propone las personas y los temas de cada grabación. La app le pasa los temas y las personas que ya existen en la bóveda para que **reutilice los mismos nombres** y no aparezcan "Presupuesto" y "Presupuestos" como temas distintos. Las fichas de `Personas/` y `Temas/` se crean vacías una sola vez; después la app solo las rehace como se explica en *Fichas de personas y de temas*, y lo que escribas en `## Mis notas` se conserva. Puedes renombrarlas o fusionarlas en Obsidian, que actualiza los enlaces solo.

```powershell
python -m transcriptor obsidian              # pasar a la bóveda lo que ya estaba procesado
python -m transcriptor obsidian --resumir    # además, regenerar los resúmenes para sacar personas y temas
```

### Buscar en tus grabaciones

En la nota **`Buscar.md`** escribe `Buscar: plan de pagos` y deja de escribir. En menos de un minuto aparecen debajo los momentos exactos donde se dijo eso: la grabación (con enlace), el minuto y quién hablaba, con las palabras resaltadas.

- Busca todas las palabras dentro de una misma intervención, sin importar tildes ni mayúsculas.
- Entre comillas busca la frase exacta.
- Es búsqueda de texto: no gasta en Claude y responde al instante.
- Muestra los 30 momentos más recientes y conserva las últimas 5 búsquedas.

Desde el PC: `python -m transcriptor buscar plan de pagos`.

### Preguntarle a Claude por tus pendientes (MCP)
En cualquier sesión o chat nuevo en este PC, Claude puede leer tus tareas y grabaciones de Obsidian.

**Qué puedes preguntar:**
- "¿Qué tengo pendiente para hoy?"
- "¿Qué tareas tengo vencidas del proyecto X?"
- "Muéstrame la nota de la reunión con Juan."

**Instalación:**
```powershell
.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
```

**Conectar a Claude Code (PowerShell):**
```powershell
claude mcp add --scope user segundo-cerebro -- C:\ruta\transcriptor\.venv\Scripts\python.exe C:\ruta\transcriptor\scripts\servidor_mcp.py
```

**Conectar a la app de escritorio:**
En *Ajustes > Desarrollador > Editar configuración* (`claude_desktop_config.json`), añade:
```json
{
  "mcpServers": {
    "segundo-cerebro": {
      "command": "C:\\ruta\\transcriptor\\.venv\\Scripts\\python.exe",
      "args": ["C:\\ruta\\transcriptor\\scripts\\servidor_mcp.py"]
    }
  }
}
```
*(Reinicia la app de Claude tras guardar).*

**Herramientas disponibles:**
| Herramienta | Descripción |
| --- | --- |
| `pendientes` | Lista tareas (filtradas por fecha y palabras clave). |
| `buscar` | Busca palabras en las grabaciones y dice el minuto exacto. |
| `leer_nota` | Lee una nota completa de Obsidian. |
| `marcar_hecha` | Marca una tarea como hecha; en menos de un minuto sale de `Pendientes.md`. |

**Privacidad:**
- Corre de forma local en tu PC: no abre puertos ni sale a internet, salvo que actives el acceso desde otro PC (abajo).
- No expone correos, WhatsApp ni Teams.
- Solo lee las notas de Obsidian que Claude necesite consultar para responderte (lo consultado sí se envía a la API de Claude).
- No funciona en el celular ni en la versión web.

#### Desde otro PC (p. ej. el del trabajo)
El otro PC consulta este por Tailscale: la bóveda no se copia. Este equipo tiene que estar encendido y conectado.

1. En PowerShell **como administrador**, desde la carpeta del proyecto (arranca con Windows):
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\tarea-segundo-cerebro.ps1
   ```
2. Publícalo dentro de tu Tailscale (se conserva al reiniciar):
   ```powershell
   tailscale serve --bg --tcp=8765 tcp://127.0.0.1:8765
   ```
3. En el otro PC, conecta Claude Code a `http://NOMBRE-COMPLETO:8765/mcp` (el que muestra `tailscale serve status`, terminado en `.ts.net`) con la cabecera `Authorization: Bearer CLAVE`. La clave está en `~/.transcriptor/mcp-red.clave` y se crea sola la primera vez.

**Qué se ve desde allá** (sección `mcp_red` de `config.yaml`): solo las grabaciones con alguno de los `temas` y sin ningún tema fuera de `temas` y `temas_junto`. Un tema nuevo queda oculto hasta que lo añadas. Para ocultar una nota concreta, ponla en `notas_excluidas`. No se ven el diario, los resúmenes semanales, las fichas ni lo escrito a mano en `Pendientes.md`. Los temas los pone la IA: revisa de vez en cuando que no se cuele algo personal. Reinicia la tarea después de cambiar `config.yaml`.

**Qué puede guardar el otro PC** (`mcp_red.guardar`): con la herramienta `guardar_trabajo`, solo tres tipos de nota, en la carpeta `Trabajo` de la bóveda:

| Tipo | Nota | Se reemplaza |
| --- | --- | --- |
| `bitacora` | `AAAA-MM-DD Bitácora de trabajo` | la del mismo día |
| `estado` | `Estado del trabajo` (sus tareas salen en Pendientes) | siempre |
| `informe` | `AAAA-MM Informe de trabajo` | el del mismo mes |

El nombre y la carpeta los pone este PC, así que no puede tocar otras notas. Al reemplazar se conservan "Mis notas" y las tareas ya hechas. Se rechaza lo que parezca una clave o una contraseña, pero es solo una red de seguridad: revisa lo que envías. Para que solo pueda consultar, pon `guardar: false`.

Lo que Claude consulte queda en el historial de conversaciones del otro PC. Para cambiar la clave, borra el archivo y reinicia la tarea. Para apagarlo: `tailscale serve --tcp=8765 off` y `scripts\tarea-segundo-cerebro.ps1 -Quitar`.

## Correos de Gmail en el segundo cerebro

Cada correo nuevo se vuelve una nota en la carpeta `Correos` de la bóveda: asunto, remitente, fecha, adjuntos (solo los nombres), el texto y un enlace para abrirlo en Gmail. Solo pide permiso de **lectura**: no puede enviar, borrar ni cambiar nada. No trae spam, promociones ni redes sociales (se cambia en `gmail.consulta`, con el mismo buscador de Gmail).

Configuración (una sola vez, ~10 min):

1. En https://console.cloud.google.com crea un proyecto (p. ej. *Segundo cerebro*) y activa la **Gmail API**.
2. En **Google Auth Platform**: tipo de usuario *Externo* y agrega tu Gmail como usuario de prueba. Luego, en *Público*, toca **Publicar app**: así el permiso no vence cada 7 días. Como es tu propia app, no hace falta que Google la verifique.
3. En **Clientes → Crear cliente**, elige *App de escritorio*. Descarga el JSON y guárdalo como `%USERPROFILE%\.transcriptor\gmail_cliente.json`.
4. En el PC:

   ```powershell
   pip install -r requirements.txt
   python -m transcriptor gmail
   ```

   Se abre el navegador. Entra con tu Gmail; Google avisa que la app *no está verificada*: toca *Avanzado → Ir a …* y acepta el permiso de lectura. Ese mismo comando trae los correos de los últimos 30 días.
5. Pon `gmail.activo: true` en `config.yaml`. Con `vigilar` corriendo, los correos nuevos llegan cada 15 minutos. Si el permiso se revoca, llega un aviso al celular; se arregla con `python -m transcriptor gmail --reautorizar`.

## Resumen 100 % local con Ollama

1. Instala Ollama desde https://ollama.com (en Windows queda corriendo en segundo plano).
2. Descarga un modelo:

   ```powershell
   ollama pull qwen3:8b
   ```

3. Úsalo solo cuando lo necesites con `--resumen-local`, o siempre poniendo `motor: ollama` en `config.yaml`.

| Modelo | RAM aprox. | Comentario |
|---|---|---|
| `qwen3:8b` (por defecto) | ~6 GB | Buen equilibrio y buen español |
| `gemma3:12b` | ~9 GB | Mejores resúmenes, más lento |
| `llama3.1:8b` | ~6 GB | Alternativa |

Si un audio es largo y no cabe en el contexto del modelo (`contexto_tokens`), se resume **por partes**: primero saca notas de cada fragmento y luego arma el resumen final. Subir `contexto_tokens` (por ejemplo a 32768) mejora los resúmenes de audios largos, pero usa más RAM.

En la Legion Go, con sus 16 GB compartidos, cierra los juegos y apps pesadas mientras resume.

## Quién habla: separar y reconocer voces (opcional)

La app separa las voces de la grabación y, una vez que **etiquetas a una persona, la reconoce sola en las siguientes grabaciones**.

### Cómo funciona, como historia

1. **Grabación 1.** La app no conoce a nadie: la transcripción sale con `HABLANTE_1`, `HABLANTE_2`... Claude añade al resumen una sección **"Posibles nombres"** con pistas (p. ej. *"le dicen 'gracias, Juan'"*).
2. **Etiquetas.** `python -m transcriptor etiquetar` te muestra lo que dijo cada voz, un audio corto para escucharla (`muestras/HABLANTE_N.wav`) y te pide el nombre. La app guarda la **huella de voz** de cada persona y regenera la transcripción y el resumen con los nombres.
3. **Grabación 2.** Si vuelve a hablar Juan, la app lo reconoce **sola**. Solo te pregunta por las voces nuevas, o te sugiere *"¿Es Ana? (55 %)"* cuando tiene dudas.
4. **Si se equivoca**, corriges con `etiquetar --todos`: la muestra equivocada se quita de esa persona y la app aprende de la corrección.

### Instalación

1. `pip install -r requirements-voces.txt` (instala PyTorch, ~1–2 GB).
2. Crea una cuenta gratis en https://huggingface.co, entra a https://huggingface.co/pyannote/speaker-diarization-community-1 y acepta las condiciones.
3. Crea un token en *Settings → Access Tokens* (tipo "Read") y ponlo en `config.yaml` (`hablantes.token_huggingface`) o como variable: `setx HF_TOKEN "hf_..."`.
4. Activa `hablantes.activo: true`, o usa `--voces` solo cuando lo necesites.

### Uso

```powershell
python -m transcriptor --voces procesar reunion.mp3
python -m transcriptor etiquetar               # todas las grabaciones con voces pendientes
python -m transcriptor etiquetar --todos "salida\2026-12-06_1030_reunion"   # revisar/corregir todo
python -m transcriptor voces                   # ver personas guardadas
python -m transcriptor voces --borrar "Juan"   # borrar la huella de voz de alguien
```

Al etiquetar: **Enter** acepta la sugerencia (o lo deja para después), **`-`** ignora esa voz (ruido, TV, alguien que no importa).

### Clasificar voces en el celular (lo más cómodo)

En la app **Grabadora** toca **Clasificar voces**. Sale una voz por pantalla y suena sola: toca el nombre de la persona, escribe otro, o **Descartar** (TV, ruido, desconocidos), y pasa a la siguiente. Con *Anterior* puedes corregir y con *Saltar* dejarla para después. También se abre desde el aviso de una grabación con voces nuevas.

El PC deja la lista en `<bóveda>/.avisos/voces.json` y la app responde en `<destino>/voces/respuestas.json`; cada archivo lo escribe un solo equipo, así que no hay copias en conflicto. Los nombres de una grabación se aplican juntos cuando terminas con todas sus voces (o a los 3 minutos sin respuestas nuevas), para rehacer el resumen una sola vez.

### Poner nombres desde Obsidian

Si la bóveda de Obsidian está activa, la nota **`Voces por nombrar.md`** lista cada voz sin nombre con un audio corto para escucharla, lo que dijo y una línea `Nombre:`. Escribe ahí el nombre, **`sí`** para aceptar la sugerencia o **`-`** para ignorar la voz. Mientras `vigilar` esté corriendo, en menos de un minuto se aplica igual que con `etiquetar`: se guarda la huella de voz, se regeneran la transcripción y el resumen, y la voz sale de la lista. Si escribes un nombre que ya existe sin tildes o con otras mayúsculas ("moises rey"), se usa el nombre que ya existe. Los audios están en `Voces/` y se borran cuando la voz ya tiene nombre.

**Unir personas.** Al final de esa misma nota está la sección **Unir personas**. Si alguien quedó con dos nombres, escribe `Unir: Juan -> Juan Pérez` (sirven `->` o `→`, y no importan las tildes). Para cambiar solo cómo se escribe un nombre, por ejemplo `Unir: MAMÁ -> Mamá`, se usa tal cual lo escribiste. En menos de un minuto queda como una sola persona: huella de voz, grabaciones, resúmenes y fichas. Es lo mismo que `voces --unir` en el PC. La nota muestra el resultado de las últimas uniones.

### Consejos

- Si sabes cuántas personas hablan, pon `num_speakers`. Es lo que más mejora la separación.
- Falla más con gente hablando al tiempo, voces muy parecidas o la grabadora lejos.
- Los umbrales (`umbral_automatico` 0.65, `umbral_sugerencia` 0.40) son un punto de partida. Si confunde personas, sube `umbral_automatico`; si pregunta demasiado, bájalo.
- **Privacidad:** las huellas de voz son datos biométricos (en Colombia, datos sensibles según la Ley 1581). Se guardan **solo en tu PC** (`salida/.voces.json`), nunca se envían a Claude. Avisa a las personas que estás grabando.

## Que todo arranque solo con Windows (sin iniciar sesión)

Para que lo que llegue del celular o de la grabadora se procese aunque nadie haya iniciado sesión (por ejemplo, después de un reinicio por actualizaciones), crea dos tareas programadas. Ejecuta esto **en PowerShell como administrador**, desde la carpeta del proyecto:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\tareas-windows.ps1
```

- **Transcriptor - vigilar**: procesa la carpeta de entrada y la grabadora USB. Su registro queda en `registros\transcriptor.log`.
- **Syncthing - al arrancar**: recibe los audios del celular. Reemplaza la tarea que solo arrancaba al iniciar sesión.

Arrancan al encender el PC, con tu usuario y en segundo plano, sin guardar tu contraseña. Se reinician solas si fallan y no se detienen al pasar a batería. Si abres `vigilar` a mano mientras la tarea corre, no arranca un segundo: avisa y sale. Para quitarlas: `scripts\tareas-windows.ps1 -Quitar`.

Si el PC entra en suspensión no se procesa nada: déjalo conectado al cargador y con la suspensión desactivada (o larga) en *Configuración → Sistema → Energía*.

## Respaldo cifrado en la nube

Si el PC se daña, no se pierde nada. Con `respaldo.activo: true`, `vigilar` hace cada día una foto cifrada con [restic](https://restic.net). La foto incluye la salida (con las huellas de voz), la entrada, los audios archivados, la bóveda y el `config.yaml`. Se guardan 7 fotos diarias, 4 semanales y 12 mensuales.

1. Instala restic: `winget install restic.restic`. En `respaldo.restic` pon la ruta a `restic.exe` si no está en el PATH.
2. Pon `respaldo.repositorio: "C:/Grabaciones/Respaldo"` y respalda una vez: `python -m transcriptor respaldar`. La primera vez se crean el repositorio y la contraseña (`~/.transcriptor/respaldo.clave`). **Guarda esa contraseña en tu gestor de contraseñas: sin ella el respaldo no se puede abrir.**
3. Con Google Drive para escritorio, ve a *Preferencias → Mi computadora → Agregar carpeta* y elige `C:\Grabaciones\Respaldo` con *Sincronizar con Google Drive*. Lo que sube va cifrado.

Para ver las fotos que hay: `python -m transcriptor respaldar --lista`. Para recuperar todo en otro PC, instala restic y baja la carpeta desde Drive. Luego ejecuta `restic -r <carpeta> restore latest --target C:\Recuperado`; te pedirá la contraseña.

## Usar dos equipos (sugerido)

```
ASUS (día a día) ──carpeta sincronizada (OneDrive / Syncthing)──► Legion Go (conectada al cargador)
                                                                    python -m transcriptor vigilar
```

Copias los audios a la carpeta sincronizada desde la ASUS. La Legion Go los transcribe y los resultados aparecen de vuelta en la ASUS.

## Opcional: GPU de la Legion Go con whisper.cpp (Vulkan)

`faster-whisper` usa la CPU, y en la Legion Go ya va bien. Si quieres más velocidad usando la Radeon 780M:

1. Compila whisper.cpp con Vulkan (`cmake -B build -DGGML_VULKAN=1 && cmake --build build --config Release`). Necesitas el Vulkan SDK y Visual Studio Build Tools.
2. Descarga `ggml-large-v3-turbo.bin`.
3. Instala ffmpeg (`winget install ffmpeg`).
4. En `config.yaml` pon `motor: whisper.cpp` y las rutas de `whisper_cpp`.

## Pruebas

```powershell
python tests\test_flujo.py
python tests\test_voces.py
python tests\test_grabadora.py
python tests\test_obsidian.py
```

Las pruebas no usan internet ni modelos: simulan Whisper, pyannote, la API de Claude y Ollama.
