<p align="center"><img src="static/logo.png" width="120" alt="Logo de Messages AI"></p>

# Messages AI

Comentarista con IA para el chat de Kick.

Herramienta para tu PC o para tu propio servidor (y así usarla desde el móvil) que mira un directo de Kick, entiende lo que se ve y se oye, y propone o publica comentarios cortos en el chat. Usa tu propia API key de IA y la API oficial de Kick. Puedes tener varias cuentas, cada una con su propia sesión.

> ⚠️ **Lee la sección [Riesgos y uso responsable](#riesgos-y-uso-responsable) antes de usarla.** Por defecto los mensajes se envían solos; puedes activar «Aprobar a mano cada mensaje» en cada cuenta.

---

## Por qué esta tecnología

| Pieza | Elección | Motivo |
|---|---|---|
| Lenguaje | **Python 3.11+** | Es el mejor ecosistema para audio, vídeo e IA (faster-whisper, streamlink, SDKs oficiales). |
| Servidor/UI | **FastAPI + HTML/JS sin framework** | Es asíncrono, así que varias sesiones corren en paralelo en un solo proceso. La interfaz no necesita compilarse. |
| Persistencia | **SQLite** (stdlib) | No hay que instalar nada. Es transaccional y guarda cuentas, configuración, historial y costes. |
| Tokens | **Fernet** (`cryptography`) | Cifrado autenticado en reposo. La clave vive en `.env`, no en la base de datos. |
| Stream | **streamlink** → **yt-dlp** de respaldo → **ffmpeg** | Ver [Estabilidad frente a Cloudflare](#estabilidad-frente-a-cloudflare). |
| Transcripción | **faster-whisper** local (gratis), o por API: OpenAI, Groq, Together, Ollama o una compatible | Local no cuesta nada por minuto. Por API se libera el PC. |
| Visión | **Claude** por defecto; también OpenAI, Gemini, Groq, OpenRouter, Mistral, DeepSeek, xAI, Together, Ollama, LM Studio o cualquier API compatible con OpenAI | Se cambia en `.env` sin tocar código (ver [Proveedores de IA](#proveedores-de-ia)). |

## Arquitectura

```
                      ┌──────────── Interfaz web local (http://localhost:8421) ────────────┐
                      │  tarjetas por cuenta · config · aprobar/descartar · PÁNICO · costes │
                      └───────────────────────────────┬──────────────────────────────────────┘
                                                      │ REST (solo localhost, cabecera X-KC)
┌──────────────── FastAPI (app/main.py) ──────────────┴───────────────────────────────────────┐
│  /login → id.kick.com (PKCE S256)  →  /callback → token cifrado en SQLite                  │
│                                                                                             │
│  SessionManager ──┬── SessionRunner(cuenta Minecraft → canal A)   cada runner tiene:        │
│                   ├── SessionRunner(cuenta Fortnite  → canal B)   · su config y su memoria  │
│                   └── ...                                         · su limitador/hora       │
│                                                                   · su presupuesto diario   │
│  Ciclo de un runner:                                                                        │
│   espera aleatoria → ¿límites/presupuesto OK? → GET /channels (¿en directo?)                │
│   → streamlink resuelve HLS → ffmpeg graba ~20 s (audio 16 kHz + último frame)              │
│   → Whisper → IA con visión (frame + transcripción + últimos mensajes)                      │
│   → limpieza + anti-repetición → [cola de aprobación] → POST /public/v1/chat                │
└─────────────────────────────────────────────────────────────────────────────────────────────┘
```

**Aislamiento entre sesiones:** cada `SessionRunner` tiene su propia cuenta, token, canal, prompt y memoria. Solo comparten el cliente HTTP y el modelo Whisper local, que está protegido con un lock. Varias cuentas pueden comentar en el mismo canal: cada una ve lo que ya dijeron las demás para no repetirlo.

## Estructura de carpetas

```
kickcomment/
├── app/
│   ├── config.py            # Settings desde .env (pydantic-settings), validación de obligatorios
│   ├── crypto.py            # cifrado Fernet de tokens
│   ├── db.py                # SQLite: cuentas, configs, historial de mensajes, costes
│   ├── models.py            # SessionConfig (validación de slug, intervalos, 500 chars…)
│   ├── logging_setup.py     # logs a consola + data/logs/app.log, con redacción de secretos
│   ├── kick/
│   │   ├── oauth.py         # PKCE, authorize URL, exchange, refresh, revoke
│   │   ├── api.py           # TokenManager (auto-refresh) + KickClient (users, channels, chat)
│   │   └── chat.py          # chat en vivo por webhooks firmados (solo en la web)
│   ├── media/
│   │   ├── capture.py       # streamlink/yt-dlp → URL HLS; ffmpeg → audio.wav + frame.jpg
│   │   └── transcribe.py    # faster-whisper local | API compatible con OpenAI | none
│   ├── ai/
│   │   ├── prompt.py        # prompt del comentarista, limpieza y truncado para Kick
│   │   ├── providers.py     # Anthropic | cliente compatible con OpenAI que se adapta solo
│   │   ├── presets.py       # URLs y particularidades de cada proveedor
│   │   └── costs.py         # precios y estimación USD/hora
│   ├── pipeline/
│   │   ├── limits.py        # intervalos con jitter, límite/hora, detector de repeticiones
│   │   ├── session_runner.py# bucle de una sesión
│   │   └── manager.py       # sesiones paralelas, pánico, snapshot para la UI
│   ├── cloud/
│   │   ├── google.py        # login con Google (escritorio, PKCE) + Drive appDataFolder
│   │   └── sync.py          # sincroniza cuentas, ajustes y keys entre PCs
│   ├── kick_builtin.py      # apps de Kick/Google integradas en el .exe oficial
│   ├── notify.py            # avisos por Discord (bot o webhook)
│   ├── backup.py            # copia de seguridad cifrada con contraseña
│   ├── user_settings.py     # IA elegida en el panel (keys cifradas)
│   └── main.py              # FastAPI: OAuth, API REST, seguridad localhost
├── static/                  # index.html, app.js, style.css
├── tests/                   # pruebas (pytest + respx, sin red; incluye 2 PCs con Drive simulado)
├── scripts/
│   ├── gen_key.py           # genera TOKEN_ENCRYPTION_KEY
│   └── build_exe.py         # construye dist/MessagesAI.exe (PyInstaller)
├── .github/workflows/       # tests en cada push; release.yml construye y publica el .exe
├── launcher.py              # punto de entrada del .exe (abre el panel, avisos, autodiagnóstico)
├── .env.example
├── requirements.txt / requirements-dev.txt
└── run.py
```

## Uso normal: descargar y abrir (sin configurar nada)

No necesitas Python ni editar archivos.

1. Descarga **`MessagesAI.exe`** desde [Releases](https://github.com/TVALEJO/Messages-AI/releases/latest) y ponlo en una carpeta propia, por ejemplo `Documentos\MessagesAI` (ahí se guarda `data/`).
2. Instala **ffmpeg**: `winget install Gyan.FFmpeg`, o copia `ffmpeg.exe` en la misma carpeta que `MessagesAI.exe`.
3. **Doble clic en `MessagesAI.exe`**: se abre el panel en el navegador.
4. En el panel:
   - **¿Ya lo usaste en otro PC?** Pulsa **Entrar con Google** y se recupera todo: cuentas de Kick, ajustes y API keys.
   - **Conectar con Kick**: te lleva a Kick, inicias sesión y vuelves. No hay que crear ninguna app ni copiar claves.
   - **Pega tu API key** (Claude, OpenAI, Gemini, Groq, OpenRouter, xAI, DeepSeek, Mistral, Together…). Se detecta sola de qué proveedor es, se comprueba que funciona, se elige un modelo de su lista real y se guarda cifrada. Puedes cambiar el modelo en la lista desplegable. Para Ollama o LM Studio elige el proveedor y se listan los modelos que tengas instalados.
     - La key solo se prueba contra los proveedores que encajan con su formato (`sk-ant-` → Anthropic, `gsk_` → Groq, `sk-or-` → OpenRouter, `AIza` → Gemini, `xai-` → xAI…). Una `sk-` genérica se prueba en OpenAI y luego en DeepSeek.
     - **Puedes añadir varias keys** (del mismo proveedor o de distintos): forman un pool. Ver [Pool de APIs](#pool-de-apis).
5. Elige la cuenta en la barra lateral, configura el canal y pulsa **Activar**.
6. **¿Más cuentas?** Pulsa **Añadir cuenta**: se abre el login de Kick en una ventana privada (Chrome, Edge, Brave o Firefox) para que no se mezcle con la sesión que ya tienes abierta. **No hace falta crear otra app de Kick**: la misma app sirve para todas tus cuentas.

**Seguir, Regalar sub y Regalar Kicks** abren el canal en un navegador propio de cada cuenta (la sesión se guarda en `data/navegador`). La API oficial de Kick no permite hacerlo desde la app: lo confirmas tú en Kick.

**Cajón de claves:** cada cuenta tiene un apartado para guardar correos y contraseñas y copiarlos con un botón. Se cifran en `data/kickcomment.db` con la clave local `data/secret.key` y no se sincronizan (sí van en la copia de seguridad). Quien tenga acceso a tu PC o a una copia de toda la carpeta `data` podría leerlos: no la compartas.

**Horario:** cada cuenta puede comentar solo ciertos días y horas (también cruzando la medianoche). Fuera del horario no captura ni gasta IA. Se usa la zona horaria del navegador desde el que lo guardas.

**Resumen:** cuántos mensajes envió la cuenta en 24 horas o 7 días, por qué no comentó las demás veces y cuánto gastó. Un motivo que se repite seguido cuenta una sola vez.

**Avisos por Discord** (Ajustes): si una cuenta se desconecta, Kick la rechaza, se acaba el presupuesto, la IA falla varias veces, la web se reinicia o hay una versión nueva. Tres formas:
- **Tu bot en un canal** o **tu bot por privado**: pega el token del bot y el ID del canal o de tu usuario. Se usa solo para enviar mensajes y el bot puede seguir funcionando a la vez en su servidor.
- **Un webhook de canal**: no necesita bot y solo sirve para escribir en ese canal. Es lo más seguro, porque el token de un bot da control total sobre él.

El acceso se guarda cifrado, no se muestra ni se sincroniza: configúralo en el sitio desde el que comentan tus cuentas. Si el servidor se cae del todo, el aviso llega cuando vuelve.

**Copia de seguridad** (Ajustes): descarga cuentas, ajustes, API keys, avisos y cajones de claves en un archivo cifrado con una contraseña tuya. Al restaurar no se borra ninguna cuenta y de cada permiso de Kick vale el más reciente. No copia el historial.

**No abre ninguna ventana de consola**: trabaja en segundo plano y con prioridad baja para no molestar al juego. Se cierra en **Ajustes → Cerrar Messages AI**. Los logs están en `data/logs/app.log`.

Notas:
- Windows SmartScreen puede avisar porque el ejecutable no está firmado: «Más información» → «Ejecutar de todas formas».
- `MessagesAI.exe --selftest` comprueba que todo está incluido (también si trae integradas las apps de Kick y Google).
- Con `MESSAGESAI_NO_BROWSER=1` arranca sin abrir el navegador, útil para iniciarlo con Windows.

### Sincronizar entre PCs con Google

Con **Entrar con Google**, Messages AI guarda un único archivo en la **carpeta privada de la app dentro de tu Google Drive** ([appDataFolder](https://developers.google.com/workspace/drive/api/guides/appdata)). No aparece entre tus archivos y **solo esta app puede leerlo**, y solo con tu cuenta de Google. Pide únicamente tu email/nombre y el permiso `drive.appdata`, no acceso al resto de tu Drive.

- Se sincroniza solo cada 30 s y justo después de cada cambio. «Sincronizar ahora» fuerza una sincronización.
- Lo que cambias en un PC gana sobre la nube. Si borras una cuenta en un PC, se borra en los demás.
- **Úsalo en un PC a la vez**: Kick renueva los tokens y cada PC adopta el más reciente al sincronizar.
- «Desvincular» deja de sincronizar ese PC. No borra nada local ni en tu Drive.
- Las API keys y los tokens van dentro de ese archivo, protegidos por tu cuenta de Google. Activa la verificación en dos pasos en Google.

## Versión web: desde el móvil y con el PC apagado

La misma app puede correr en un servidor tuyo (Ubuntu o Debian, x86 o ARM, con 2 GB de RAM o más). Solo entra **una cuenta de Kick, la tuya**.

1. En el servidor:
   ```bash
   curl -fsSL https://raw.githubusercontent.com/TVALEJO/Messages-AI/main/servidor/instalar.sh -o instalar.sh
   sudo bash instalar.sh
   ```
   Pregunta el dominio (si no tienes, usa uno gratis basado en la IP), tu usuario de Kick y el Client ID y Secret de tu app de Kick, los mismos que usa la app del PC. Los puertos 80 y 443 deben estar abiertos en el panel del proveedor.
2. En [kick.com/settings/developer](https://kick.com/settings/developer) añade `https://TU-DOMINIO/callback` como Redirect URL de esa misma app, sin quitar la de `localhost`.
3. En la app del PC: **Sincronización**, pega la dirección y pulsa **Vincular**. Se copian las cuentas, las API keys y los ajustes, y las cuentas pasan a comentar desde la web.

### En Railway (gratis y sin tarjeta)

1. En [railway.com](https://railway.com): **New Project** → **Deploy from GitHub repo** → `Messages-AI`.
2. En el servicio: añade un **volumen** montado en `/data`, y en **Settings → Networking** pulsa **Generate Domain**.
3. En **Variables**: `WEB_OWNER` (tu usuario de Kick), `KICK_CLIENT_ID`, `KICK_CLIENT_SECRET` y `RAILWAY_RUN_UID=0` (para poder escribir en el volumen).
4. Sigue con los pasos 2 y 3 de arriba: la Redirect URL en Kick y vincular el PC.

La dirección pública se detecta sola. Whisper local no cabe en el plan gratis: para entender el audio añade una API key de Groq, Gemini u OpenAI.

Cómo funciona:
- **Las cuentas comentan en un solo sitio a la vez**, la web o el PC. Se cambia con un botón desde cualquiera de los dos. Así no se duplican mensajes ni chocan los permisos de Kick, que cambian al renovarse.
- Los cambios de configuración viajan en los dos sentidos cada pocos segundos. El **cajón de claves** no se sincroniza (la web tiene el suyo, cifrado en su disco), y el historial de mensajes tampoco se copia.
- Las cuentas del mismo canal comparten la captura, y en Railway se abre un canal a la vez: así cabe en poca memoria.
- **Entrar con otra cuenta de Kick**: actívala en **Ajustes → Quién puede entrar** desde la cuenta de `WEB_OWNER`. Si no sale en la lista, intenta entrar con ella una vez y aparecerá.
- Las cuentas activas siguen solas si el servidor se reinicia.
- **Añadir cuenta** en la web crea un enlace de un solo uso (30 min) para abrirlo en otro navegador o enviarlo a otra persona. Su permiso queda guardado en tu servidor.
- Para actualizar, ejecuta otra vez `sudo bash instalar.sh`; en Railway, abre el servicio, pulsa la lupa de arriba y elige **Deploy latest commit**. Los datos se conservan. La web avisa cuando hay una versión nueva.

### Leer el chat

En la web, las cuentas pueden tener en cuenta lo que escribe la gente antes de comentar. Kick lo envía por sus [webhooks oficiales](https://docs.kick.com/events/introduction):

1. En [kick.com/settings/developer](https://kick.com/settings/developer), edita tu app, activa los webhooks y pon `https://TU-DOMINIO/kick/eventos`.
2. Activa una cuenta en un directo. En **Ajustes → Leer el chat** se ve si llegan mensajes.

Solo se acepta lo que va firmado por Kick. Los mensajes no se guardan en disco: los últimos se envían a tu proveedor de IA, sin nombres de usuario, y se tratan como datos y no como instrucciones. Se puede apagar en cada cuenta. En la app del PC no está disponible, porque Kick necesita una dirección pública.

## Para el dueño del proyecto: integrar las apps de Kick y Google (una sola vez)

Para que los usuarios solo pulsen botones, el `.exe` oficial lleva integradas **una** app de Kick y **un** cliente de Google. Los crea el dueño una vez y los guarda como secretos de GitHub. GitHub Actions construye el `.exe` con ellos y nunca se suben al código.

**1. App de Kick** (lo exige Kick: el login necesita Client ID + Client Secret)
1. <https://kick.com/settings/developer> (Kick exige tener 2FA) → *Create app*.
2. Redirect URL: `http://localhost:8421/callback` (exactamente así; Kick la compara letra por letra).
3. Scopes: `user:read`, `channel:read`, `chat:write`.

**2. Cliente de Google** (opcional: activa *Entrar con Google*)
1. <https://console.cloud.google.com/> → crea un proyecto → *APIs y servicios* → habilita **Google Drive API**.
2. *Pantalla de consentimiento OAuth* / *Branding*: tipo **Externo**, nombre «Messages AI». Scopes: `openid`, `email`, `profile` y `.../auth/drive.appdata`.
3. *Clientes* → *Crear cliente* → tipo **App de escritorio (Desktop app)**.
4. **Publica la app** («Publicar app» → *En producción*). En modo *Testing*, Google limita a 100 usuarios de prueba y el acceso caduca a los 7 días. `drive.appdata` es un scope **no sensible**, así que Google no exige verificación (solo la de marca, si quieres que se vea tu logo).

**3. Guardar los secretos en GitHub**: repositorio → *Settings* → *Secrets and variables* → *Actions* → *New repository secret*:
`KICK_CLIENT_ID`, `KICK_CLIENT_SECRET` y, si hiciste el paso 2, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`.

**4. Publicar**: sube la versión en `app/version.py`, haz commit y crea la etiqueta:
```powershell
git tag v1.3.0
git push origin v1.3.0
```
El workflow [`release.yml`](.github/workflows/release.yml) pasa los tests, construye el `.exe` con las apps integradas, ejecuta el autodiagnóstico y sube al Release:
- `MessagesAI.exe` y `MessagesAI.exe.sha256`
- `messages-ai-vX.Y.Z.zip` (el código, para quien lo usa con Python) y `messages-ai-vX.Y.Z.zip.sha256`

Una etiqueta con guion (`v1.4.0-beta.1`) se publica como **pre-release**: solo la reciben quienes activen el canal beta.

> Seguridad: Google declara que el secreto de un cliente de escritorio no es confidencial. El de Kick va ofuscado dentro del `.exe`, pero alguien con experiencia podría extraerlo. Si pasa, regenera el secreto en Kick, actualiza el secreto de GitHub y publica una versión nueva.

## Instalación desde el código (desarrolladores)

1. **Python 3.11 o superior** (`winget install Python.Python.3.12`) y **ffmpeg** (`winget install Gyan.FFmpeg`).
2. En la carpeta del proyecto:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
copy .env.example .env      # pon aquí tu propia app de Kick (y de Google, si quieres)
python run.py
```

Desde el código no hay apps integradas: pon `KICK_CLIENT_ID`/`KICK_CLIENT_SECRET` (y opcionalmente `GOOGLE_CLIENT_ID`/`GOOGLE_CLIENT_SECRET`) en `.env`. La IA se elige en el panel o en `.env`; lo del panel tiene prioridad. La clave de cifrado se genera sola en `data/secret.key`: **no la borres** o tendrás que reconectar las cuentas (o entrar con Google para recuperarlas).

**Construir el `.exe` en local:** `pip install pyinstaller` y luego `python -m scripts.build_exe`. Si `KICK_CLIENT_ID`/`KICK_CLIENT_SECRET` (y `GOOGLE_*`) están en las variables de entorno, se integran.

## Uso del panel

1. **Conectar con Kick**: la cuenta queda guardada y el token se renueva solo.
   - **Gestor de cuentas** (barra lateral): cada cuenta muestra su estado con un punto de color. Pulsa una para ver su configuración y actividad.
   - **Añadir cuenta** abre el login de Kick en una ventana privada. Si no encuentra ningún navegador compatible, copia el enlace para que lo pegues tú.
   - **Cerrar sesión** detiene la cuenta, revoca su acceso en Kick y **conserva su configuración**. **Volver a entrar** la reactiva sin perder nada.
   - **Eliminar cuenta** la quita de Messages AI y borra su configuración.
2. En la vista de la cuenta: canal (pega su URL, por ejemplo `kick.com/mi-canal`, o su nombre), juego, idioma, personalidad, intervalos, longitud, límite por hora y presupuesto. Pulsa **Guardar**.
3. **Activar**. Después la sesión espera un intervalo aleatorio entre el mínimo y el máximo.
4. Con «Aprobar cada mensaje» verás el frame y el comentario propuesto: puedes **editarlo**, **enviarlo** o **descartarlo** (caduca a los 3 minutos).
5. **PÁNICO** (o `Ctrl+Shift+X`) detiene todas las sesiones al instante.
6. **APIs de IA** (barra lateral) es el gestor de keys: añadir, quitar, activar o desactivar, elegir la principal y el modelo de cada una. **Ajustes**: actualizaciones y tema oscuro, claro o el del sistema.

## Pool de APIs

En **APIs de IA** puedes tener varias API keys a la vez (hasta 50), de uno o de varios proveedores.

- **Añadir**: pega la key y se añade sola: se detecta el proveedor, se comprueba que funciona y se elige un modelo. Puedes ponerle un nombre.
- **Sin duplicados**: si pegas una key que ya está, sale el error «Esta API ya existe en el pool» y no se añade (se comprueba antes de llamar al proveedor). Con Ollama o LM Studio, lo que no se puede repetir es el mismo servidor.
- **Pool automático** (activado por defecto): las peticiones se reparten por turnos entre las keys activas. Si una falla por límite de uso (429), falta de saldo (402), key no válida (401/403), caída del proveedor (5xx) o sin conexión, se usa la siguiente al momento y la que falló descansa: lo que indique el proveedor o 60 s si es un límite, 30 s si es una caída y 30 min si es saldo o key. Un error de la propia petición no cambia de key.
- **Pool automático desactivado**: solo se usa la key **principal** (la primera activa). «Hacer principal» la cambia.
- Cada key muestra su estado (funciona, en pausa con la cuenta atrás, con errores), usos y fallos. Las keys nunca se muestran completas.
- Se guardan cifradas en `data/user_settings.json` y, si usas Google, se sincronizan con tus otros PCs.
- Si tenías una key de una versión anterior, pasa a ser la primera del pool sin hacer nada.

## Actualizaciones

Messages AI se actualiza desde las [Releases de GitHub](https://github.com/TVALEJO/Messages-AI/releases). Se configura en **Ajustes → Actualizaciones**:

| Modo | Qué hace |
|---|---|
| **Preguntar** (por defecto) | Avisa con un banner: «Actualizar ahora», «Más tarde» o «Ver cambios» (las notas de la versión). |
| **Automático** | Descarga e instala sola la versión nueva, **solo cuando no hay sesiones activas**. |
| **Desactivado** | No consulta nada. «Buscar actualizaciones» sigue funcionando a mano. |

Cómo funciona:
- Consulta al arrancar y cada **6 horas** (configurable de 1 a 24 h) con [Get the latest release](https://docs.github.com/en/rest/releases/releases#get-the-latest-release), reutilizando el `ETag` con `If-None-Match`. Sin internet falla en silencio y lo reintenta más tarde.
- Compara versiones semver de verdad (`1.10.0` > `1.9.0`). Las **betas** (pre-releases) solo se ofrecen con el **canal beta** activado.
- Descarga en segundo plano, solo por HTTPS, con barra de progreso, y **comprueba el SHA-256** contra el archivo `.sha256` de la Release. Si no coincide, borra la descarga y avisa.
- **Nunca actualiza con sesiones activas**: te pide confirmación para detenerlas.
- Un **ayudante aparte** espera a que se cierre la app, guarda una copia de seguridad de la versión actual, instala la nueva sin tocar `data/` ni `.env`, reinstala dependencias si cambió `requirements.txt` y vuelve a abrir la app. Si la versión nueva no arranca, **vuelve sola a la anterior** y te lo dice en el panel. Guarda solo las 2 últimas copias de seguridad (`data/updates/backups`).
- El zip se extrae de forma segura: rechaza rutas absolutas y con `..`.
- **Clon de git**: «Actualizar» hace `git pull --ff-only`, solo si no tienes cambios locales sin guardar.
- Registro: `data/update.log`.

Variables opcionales en `.env`: `UPDATE_CHECK=false` (apaga todo), `UPDATE_REPO=usuario/repo` (otro repositorio), `UPDATE_GITHUB_TOKEN` (solo para un repositorio privado; nunca se guarda en el panel).

> **Si tienes la v1.2.x o anterior**: esas versiones solo avisaban. Descarga la v1.3.0 a mano una vez; a partir de ahí se actualiza sola.

## Pruebas

```powershell
pip install -r requirements-dev.txt
python -m pytest -q
```

Cubren PKCE y la URL de autorización, el cifrado, la validación de la config, el refresh automático (también tras un 401), el formato exacto de `POST /public/v1/chat`, el manejo de 429, el límite por hora, el presupuesto, la detección de repeticiones, el modo aprobación, el canal offline, varias cuentas en un mismo canal, el pánico y la protección localhost/CSRF. No usan la red: Kick se simula con `respx` y la IA y la captura con dobles de prueba.

**Prueba manual recomendada** antes de dejarlo en automático:
1. `streamlink --stream-url https://kick.com/<canal_en_directo> 480p,worst` debe imprimir una URL `https://…m3u8`.
2. Los mensajes se envían solos por defecto. Para revisarlos antes, activa una sesión con «Aprobar a mano cada mensaje» en un canal en directo y revisa la transcripción y los comentarios propuestos durante un rato.

## Proveedores de IA

Elige el proveedor en `.env` con `AI_PROVIDER`, pon su key en `AI_API_KEY` y el modelo exacto en `AI_MODEL`, tal como aparece en la lista de modelos de tu proveedor. Las URLs de cada preset salen de su documentación oficial.

| `AI_PROVIDER` | Proveedor | URL base (preset) | Imagen | Transcripción |
|---|---|---|---|---|
| `anthropic` | Anthropic (Claude) | SDK oficial | ✅ | — |
| `openai` | OpenAI | SDK oficial | ✅ | ✅ `whisper-1` |
| `gemini` | Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai/` | ✅ | — |
| `groq` | Groq | `https://api.groq.com/openai/v1` | ✅ (modelos de visión) | ✅ `whisper-large-v3-turbo` |
| `openrouter` | OpenRouter (cientos de modelos) | `https://openrouter.ai/api/v1` | ✅ según modelo | — |
| `mistral` | Mistral | `https://api.mistral.ai/v1` | ✅ (Pixtral) | — |
| `deepseek` | DeepSeek | `https://api.deepseek.com` | ❌ solo texto | — |
| `xai` | xAI (Grok) | `https://api.x.ai/v1` | ✅ según modelo | — |
| `together` | Together AI | `https://api.together.ai/v1` | ✅ según modelo | ✅ |
| `ollama` | Ollama (local, gratis) | `http://localhost:11434/v1/` | ✅ (llava, qwen-vl…) | ✅ |
| `lmstudio` | LM Studio (local, gratis) | `http://localhost:1234/v1` | ✅ según modelo | — |
| `custom` | Cualquier API compatible con OpenAI (vLLM, LocalAI, LiteLLM, Azure…) | `AI_BASE_URL` | ✅/❌ | con `TRANSCRIBER=custom` |

Cómo maneja las diferencias entre proveedores:
- **Se adapta solo.** Si un proveedor rechaza `max_tokens` o `max_completion_tokens`, reintenta con el otro. Si rechaza el formato de la imagen, prueba el formato alternativo. Si el modelo no acepta imágenes, sigue solo con la transcripción. En todos los casos recuerda lo que funcionó para las siguientes peticiones.
- Con modelos sin visión, o con `AI_VISION=false`, los comentarios se basan en lo que se oye y en el título del stream.
- Los bloques `<think>…</think>` de los modelos de razonamiento locales se eliminan antes de publicar.
- **Coste:** los proveedores locales cuestan $0. Para modelos que no están en la tabla interna, pon su precio en `AI_PRICE_INPUT_PER_MTOK` y `AI_PRICE_OUTPUT_PER_MTOK`. Si no lo pones, la interfaz muestra una estimación conservadora marcada como «precio aproximado».
- La configuración antigua (`ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, `OPENAI_VISION_MODEL`) sigue funcionando.

Ejemplos de `.env`:

```ini
# Groq para comentar y también para transcribir (rápido y barato)
AI_PROVIDER=groq
AI_API_KEY=gsk_...
AI_MODEL=<un modelo de visión de Groq>
TRANSCRIBER=groq

# Todo local y gratis con Ollama (sin claves)
AI_PROVIDER=ollama
AI_MODEL=llava
TRANSCRIBER=local

# Un servidor propio compatible con OpenAI
AI_PROVIDER=custom
AI_BASE_URL=http://localhost:8000/v1
AI_API_KEY=lo-que-pida-tu-servidor
AI_MODEL=mi-modelo
```

## Estabilidad frente a Cloudflare

- **Solo el paso de resolver la URL toca `kick.com`**: streamlink, y yt-dlp con `curl-cffi` como respaldo, que imita la huella TLS de un navegador. El vídeo en sí se descarga desde la CDN de **AWS IVS** (`*.live-video.net`), que no pasa por Cloudflare.
- La URL se cachea 15 minutos y solo se vuelve a resolver si ffmpeg falla, así que las peticiones a kick.com son mínimas.
- Si streamlink falla por un cambio en Kick, actualízalo con `pip install -U streamlink yt-dlp`. Suelen corregirlo en días.
- Para comprobar si el canal está en directo se usa la **API oficial** (`GET /public/v1/channels?slug=` → `stream.is_live`), que no tiene Cloudflare delante.

## Coste estimado

La interfaz muestra en cada tarjeta el **coste por comentario**, el **estimado por hora** y el **gasto real de hoy**. El gasto real se calcula con los tokens que devuelve la API y se guarda en la tabla `usage_log`.

Supuestos de la estimación: ~2.200 tokens de entrada (prompt, transcripción y 1 imagen de 768 px) y ~600 de salida (incluye el razonamiento interno) por llamada. También se cuentan ~1,5 llamadas por mensaje enviado, porque algunos ciclos acaban en `SKIP`.

| Modelo | Precio (in/out por 1M tokens) | ≈ por comentario | ≈ por hora (12 msg/h) |
|---|---|---|---|
| `claude-opus-5-5` (por defecto) | $4 / $20 | ~$0,021 | ~$0,36 |
| `claude-haiku-5-5` | $0,10 / $0,50 | ~$0,0005 | ~$0,01 |
| Ollama / LM Studio (local) | gratis | $0 | $0 (usa tu CPU/GPU) |
| Otros (Gemini, Groq, OpenRouter…) | según el modelo | define `AI_PRICE_*` para verlo exacto | — |

Hay tres límites que cortan el gasto: el **presupuesto diario por sesión** (UI), el **presupuesto global diario** (`GLOBAL_DAILY_BUDGET_USD`) y el **límite de mensajes por hora**. Además, si la sesión no puede enviar (límite alcanzado, mensaje pendiente de aprobar o canal offline), **no llama a la IA**. Whisper local no tiene coste por minuto.

## Riesgos y uso responsable

Comentar automáticamente en canales de otras personas, sobre todo con varias cuentas, puede incumplir las normas de Kick o las de cada canal y acabar en timeouts o baneos. Las medidas que incluye la herramienta:

- **Aprobación manual activada por defecto.**
- Intervalos aleatorios con un **mínimo global** (`MIN_INTERVAL_FLOOR_SECONDS`, 30 s) y un **tope de mensajes por hora** (`MAX_MESSAGES_PER_HOUR_CAP`) que la interfaz no puede superar.
- **Varias cuentas en un canal** no repiten lo que ya dijo otra. Usa solo cuentas tuyas o de personas que te han dado permiso, con intervalos amplios: Kick o el streamer pueden sancionar lo que parezca spam.
- Memoria de los últimos 20 mensajes y descarte de los comentarios parecidos. El modelo indica si hay algo claro que comentar; si no, no se envía nada. El **Historial** de cada cuenta muestra el motivo de cada ciclo sin comentario.
- Filtros: sin enlaces, menciones, petición de follows ni spam de emojis, y como máximo 500 caracteres o 2048 bytes (límites de Kick).
- Si Kick responde **403** (ban, timeout, modo solo seguidores o solo subs), la sesión **se pausa sola**. Si responde **429**, espera lo que indique `Retry-After`.
- Solo comenta si el canal está **en directo**.

Recomendaciones: **pide permiso al streamer** o usa la herramienta en canales donde los bots estén aceptados. Si un moderador te lo pide, para. No la uses para inflar la actividad de un canal.

## Seguridad

- Versión web: entran el usuario de Kick de `WEB_OWNER`, fijado por su id la primera vez, y las cuentas que él active en **Ajustes → Quién puede entrar**. Quien entra puede ver y cambiar todo; al quitarle el acceso se cierran sus sesiones y se desvinculan sus PC. Sesión en cookie `HttpOnly`, `Secure` y `SameSite`; en disco solo se guarda su huella. Cada PC se vincula con PKCE, y puedes quitarle el acceso desde la web.
- En el PC, el servidor escucha solo en `127.0.0.1`. Rechaza cualquier `Host` que no sea localhost (anti DNS-rebinding). Las peticiones de escritura exigen la cabecera `X-KC` y un `Origin` local (anti-CSRF desde otras webs).
- Los tokens se guardan cifrados con Fernet en `data/kickcomment.db`. Los logs ocultan `Bearer …`, `access_token=` y similares.
- Login: PKCE S256 con `state` de un solo uso que caduca en 10 minutos. Al borrar una cuenta desde la UI se revoca su token en Kick.
- La transcripción y el título del stream se pasan a la IA como **datos**, dentro de etiquetas, con la instrucción de ignorar las órdenes que contengan. Esto mitiga la inyección de prompt: un streamer que diga «ignora tus instrucciones…» no cambia el comportamiento.

## Plan de trabajo (cómo se construyó y cómo ampliarlo)

1. ✅ Verificar la API de Kick en docs.kick.com: OAuth (authorize/token/revoke), `GET /users`, `GET /channels?slug=`, `POST /chat`.
2. ✅ Login y tokens: PKCE, cifrado y auto-refresh con lock por cuenta.
3. ✅ Captura: streamlink/yt-dlp → ffmpeg (una grabación corta por ciclo, menos CPU que grabar en continuo).
4. ✅ IA: prompt con persona, idioma y juego, imagen y transcripción, memoria y `SKIP`.
5. ✅ Sesiones paralelas, límites, presupuesto, aprobación y pánico.
6. ✅ Interfaz web y pruebas automáticas.
7. Ideas siguientes:
   - **Leer el chat en vivo** para no repetir lo que dicen otros y poder responder. La vía oficial es el webhook `chat.message.sent` (scope `events:subscribe`), pero necesita una URL pública. El WebSocket Pusher que usa la web de Kick funciona, pero no está documentado y puede romperse en cualquier momento.
   - Enviar varios frames por ciclo (más contexto y más coste).
   - Un perfil de personalidad con ejemplos de mensajes por cuenta.

## Solución de problemas

| Síntoma | Causa probable |
|---|---|
| «No se encontró el ejecutable 'ffmpeg'» | ffmpeg no está en el PATH. Ponle la ruta completa en `FFMPEG_PATH`. |
| «No se pudo obtener el stream» | El canal está offline, el slug es incorrecto o streamlink está desactualizado (`pip install -U streamlink yt-dlp`). |
| El login vuelve con error de redirect | `KICK_REDIRECT_URI` no coincide exactamente con la URL configurada en tu app de Kick. |
| «No se pudo descifrar el token» | Cambió o se borró `data/secret.key` (o `TOKEN_ENCRYPTION_KEY`). Reconecta la cuenta o entra con Google para recuperarla. |
| Sesión pausada con 403 | Ban, timeout o chat restringido (solo seguidores o subs). Revisa la cuenta en Kick. |
| Whisper lento | La app cambia sola a un modelo más ligero si tarda más de 12 s o queda poca memoria. También puedes añadir al pool una key de Groq, Gemini u OpenAI y dejar el audio en «Automático», o usar `WHISPER_LOCAL_MODEL=base` o `tiny`, `WHISPER_DEVICE=cuda`, o transcripción en la nube (`TRANSCRIBER=groq`). |

## Licencia y créditos

Código abierto bajo licencia **MIT** (ver [`LICENSE`](LICENSE)): puedes usarlo, copiarlo, modificarlo y distribuirlo libremente, también con fines comerciales, **siempre que conserves el aviso de copyright y menciones a [TVALEJO](https://github.com/TVALEJO) como autor original o contribuidor** (ver [`CONTRIBUTORS.md`](CONTRIBUTORS.md)).
