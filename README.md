# Messages AI

Comentarista con IA para el chat de Kick.

Herramienta local (corre en tu PC) que mira un directo de Kick, entiende lo que se ve y se oye, y propone o publica comentarios cortos en el chat. Usa tu propia API key de IA y la API oficial de Kick. Puedes tener varias cuentas, cada una con su propia sesión.

> ⚠️ **Lee la sección [Riesgos y uso responsable](#riesgos-y-uso-responsable) antes de usarla.** Por defecto cada mensaje necesita tu aprobación.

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

**Aislamiento entre sesiones:** cada `SessionRunner` tiene su propia cuenta, token, canal, prompt y memoria. Solo comparten el cliente HTTP y el modelo Whisper local, que está protegido con un lock. Además, por defecto **una cuenta no puede comentar en un canal donde ya comenta otra de tus cuentas** (`ALLOW_MULTIPLE_ACCOUNTS_SAME_CHANNEL=false`).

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
│   │   └── api.py           # TokenManager (auto-refresh) + KickClient (users, channels, chat)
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
│   └── main.py              # FastAPI: OAuth, API REST, seguridad localhost
├── static/                  # index.html, app.js, style.css
├── tests/                   # 50 pruebas (pytest + respx, sin red)
├── scripts/
│   ├── gen_key.py           # genera TOKEN_ENCRYPTION_KEY
│   └── build_exe.py         # construye dist/MessagesAI.exe (PyInstaller)
├── launcher.py              # punto de entrada del .exe (primer arranque, avisos, autodiagnóstico)
├── .env.example
├── requirements.txt / requirements-dev.txt
└── run.py
```

## Opción rápida: ejecutable para Windows (.exe)

No necesitas instalar Python.

1. Descarga **`MessagesAI.exe`** desde [Releases](https://github.com/TVALEJO/messages-ai/releases/latest) y ponlo en una carpeta propia, por ejemplo `Documentos\MessagesAI`. Ahí se guardarán `.env` y `data/`.
2. Instala **ffmpeg**: `winget install Gyan.FFmpeg`. También puedes copiar `ffmpeg.exe` en la misma carpeta que `MessagesAI.exe`.
3. **Doble clic en `MessagesAI.exe`.** La primera vez crea `.env` con la clave de cifrado ya generada y lo abre en el Bloc de notas. Rellena tus datos de Kick y de IA (ver [Configuración](#configuración)), guarda y vuelve a abrirlo.
4. A partir de ahí, cada doble clic abre el panel en el navegador. **La ventana negra es el programa**: muestra los logs y, si la cierras, se detiene. Si ya estaba abierto, solo abre el panel.

Notas:
- Windows SmartScreen puede avisar porque el ejecutable no está firmado: «Más información» → «Ejecutar de todas formas». Algunos antivirus marcan por error los ejecutables hechos con PyInstaller. Si no te fías, ejecuta desde el código o constrúyelo tú mismo (abajo).
- El primer arranque de cada sesión tarda unos segundos porque el `.exe` se descomprime.
- `MessagesAI.exe --selftest` comprueba que todo está incluido: streamlink con el plugin de Kick, yt-dlp, Whisper, los SDKs de IA y el panel.
- Con la variable `MESSAGESAI_NO_BROWSER=1` arranca sin abrir el navegador, útil para iniciarlo con Windows.

**Construirlo tú mismo:**

```powershell
pip install -r requirements.txt pyinstaller
python -m scripts.build_exe      # genera dist\MessagesAI.exe
```

## Instalación desde el código (Windows)

1. **Python 3.11 o superior**: instálalo desde python.org (marca «Add to PATH») o con `winget install Python.Python.3.12`.
2. **ffmpeg**: `winget install Gyan.FFmpeg` (después abre una terminal nueva y comprueba con `ffmpeg -version`).
3. En la carpeta del proyecto:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

`streamlink` y `yt-dlp` se instalan con pip dentro del entorno. `faster-whisper` descarga el modelo la primera vez (~500 MB con `small`). Si tienes GPU NVIDIA con CUDA, pon `WHISPER_DEVICE=cuda`.

## Configuración

### 1. Crea la app en Kick

1. Ve a <https://kick.com/settings/developer> (Kick exige tener 2FA activado).
2. Crea una app con la **Redirect URL** `http://localhost:8421/callback`.
   - Usa `localhost` y no `127.0.0.1`: la propia documentación de Kick avisa de un problema con redirects a `127.0.0.1`.
3. Activa los scopes **`user:read`**, **`channel:read`** y **`chat:write`**.
4. Copia el **Client ID** y el **Client Secret**.

### 2. Rellena `.env`

```powershell
copy .env.example .env
python -m scripts.gen_key      # copia la salida en TOKEN_ENCRYPTION_KEY
notepad .env
```

Obligatorias: `KICK_CLIENT_ID`, `KICK_CLIENT_SECRET`, `TOKEN_ENCRYPTION_KEY` más `AI_PROVIDER`, `AI_API_KEY` y `AI_MODEL` (ver [Proveedores de IA](#proveedores-de-ia)). Si falta alguna, la app se niega a arrancar y te dice cuál falta.

> Guarda una copia de `TOKEN_ENCRYPTION_KEY`. Si la pierdes o la cambias, los tokens guardados no se pueden descifrar y tendrás que reconectar las cuentas.

## Ejecutar

```powershell
.\.venv\Scripts\Activate.ps1
python run.py
```

Se abre `http://localhost:8421`. Después:

1. **Conectar cuenta**: inicia sesión en Kick y autoriza la app. La cuenta queda guardada y el token se renueva solo con el refresh token.
   - **Para añadir otra cuenta** sin cerrar sesión en Kick: pulsa «Copiar enlace de login» y ábrelo en una **ventana privada**. Si no, Kick reutiliza la sesión que ya tienes abierta en el navegador.
2. En la tarjeta de la cuenta: canal (slug), juego, idioma, personalidad, intervalos, longitud, límite por hora y presupuesto. Pulsa **Guardar**.
3. **Activar**. El primer ciclo tarda unos 8 s más la captura. Después la sesión espera un intervalo aleatorio entre el mínimo y el máximo.
4. Con «Aprobar cada mensaje» activado verás el frame y el comentario propuesto. Puedes **editarlo**, **enviarlo** o **descartarlo**. Si no lo apruebas en 3 minutos caduca, porque ya no sería en tiempo real.
5. **PÁNICO** (o `Ctrl+Shift+X`) detiene todas las sesiones al instante. No se puede reactivar nada hasta pulsar «Desactivar pánico».

## Actualizaciones

Al arrancar, Messages AI consulta la última versión publicada en GitHub con el endpoint [Get the latest release](https://docs.github.com/en/rest/releases/releases#get-the-latest-release), que no tiene en cuenta borradores ni versiones preliminares. Si hay una más nueva, el panel muestra un aviso con el enlace de descarga.

- Consulta **como mucho una vez al día** y reutiliza el `ETag` con `If-None-Match`, siguiendo las [buenas prácticas de la API](https://docs.github.com/en/rest/using-the-rest-api/best-practices-for-using-the-rest-api). Si nada ha cambiado, GitHub responde `304`, que no gasta cuota.
- **Solo avisa**: no descarga ni instala nada. Si no hay internet, no pasa nada.
- Para desactivarlo pon `UPDATE_CHECK=false` en `.env`. Si publicas tu propio fork, cambia `UPDATE_REPO=usuario/repo`.

**Publicar una versión nueva** (para mantenedores):
1. Sube `__version__` en `app/version.py`, por ejemplo `1.2.0`.
2. Ejecuta `python -m pytest -q` y `python -m scripts.build_exe`.
3. Haz commit y push, y crea la Release con la etiqueta `v1.2.0` adjuntando `dist/MessagesAI.exe`:
   `gh release create v1.2.0 dist/MessagesAI.exe --title "Messages AI v1.2.0" --notes "..."`

## Pruebas

```powershell
pip install -r requirements-dev.txt
python -m pytest -q
```

Cubren PKCE y la URL de autorización, el cifrado, la validación de la config, el refresh automático (también tras un 401), el formato exacto de `POST /public/v1/chat`, el manejo de 429, el límite por hora, el presupuesto, la detección de repeticiones, el modo aprobación, el canal offline, la regla de una cuenta por canal, el pánico y la protección localhost/CSRF. No usan la red: Kick se simula con `respx` y la IA y la captura con dobles de prueba.

**Prueba manual recomendada** antes de dejarlo en automático:
1. `streamlink --stream-url https://kick.com/<canal_en_directo> 480p,worst` debe imprimir una URL `https://…m3u8`.
2. Activa una sesión con «Aprobar cada mensaje» en un canal en directo y revisa la transcripción y los comentarios propuestos durante un rato.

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
- **Una sola cuenta tuya por canal** a la vez.
- Memoria de los últimos 20 mensajes y descarte de los comentarios parecidos. El modelo además puede responder `SKIP` cuando no hay nada que decir.
- Filtros: sin enlaces, menciones, petición de follows ni spam de emojis, y como máximo 500 caracteres o 2048 bytes (límites de Kick).
- Si Kick responde **403** (ban, timeout, modo solo seguidores o solo subs), la sesión **se pausa sola**. Si responde **429**, espera lo que indique `Retry-After`.
- Solo comenta si el canal está **en directo**.

Recomendaciones: **pide permiso al streamer** o usa la herramienta en canales donde los bots estén aceptados. Si un moderador te lo pide, para. No la uses para inflar la actividad de un canal.

## Seguridad

- El servidor escucha solo en `127.0.0.1`. Rechaza cualquier `Host` que no sea localhost (anti DNS-rebinding). Las peticiones de escritura exigen la cabecera `X-KC` y un `Origin` local (anti-CSRF desde otras webs).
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
| «No se pudo descifrar el token» | Cambiaste `TOKEN_ENCRYPTION_KEY`. Reconecta la cuenta. |
| Sesión pausada con 403 | Ban, timeout o chat restringido (solo seguidores o subs). Revisa la cuenta en Kick. |
| Whisper lento | Usa `WHISPER_LOCAL_MODEL=base` o `tiny`, `WHISPER_DEVICE=cuda`, o transcripción en la nube (`TRANSCRIBER=groq`). |

## Licencia y créditos

Código abierto bajo licencia **MIT** (ver [`LICENSE`](LICENSE)): puedes usarlo, copiarlo, modificarlo y distribuirlo libremente, también con fines comerciales, **siempre que conserves el aviso de copyright y menciones a [TVALEJO](https://github.com/TVALEJO) como autor original o contribuidor** (ver [`CONTRIBUTORS.md`](CONTRIBUTORS.md)).
