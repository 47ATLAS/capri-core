# Capri — backend FastAPI, Fase 3.1

Backend independiente del Proyecto Capri: orquestación Gemini/Ollama/fake, memoria Mem0/local, psique W++, finanzas SQLite y telemetría. La Fase 3.1 conecta la última muestra móvil validada con el prompt cognitivo. Fish Audio y ElevenLabs sintetizan exclusivamente en el cliente; no se incorporan llaves TTS al servidor.

## Instalación y arranque

Python 3.11+, Git y dependencias de `requirements.txt`. Verificado con Python 3.14.4 en Windows.

```powershell
git clone --branch fase-3.1-fish-audio https://github.com/47ATLAS/capri-core.git
cd capri-core
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.fase3.example .env }
.\.venv\Scripts\python.exe -m uvicorn capri_core.main:create_app --factory --host 127.0.0.1 --port 8000
```

Configurar una **`CAPRI_API_KEY` propia, aleatoria y compartida solo con el cliente/Tasker**. Es la única llave obligatoria. La plantilla selecciona `CAPRI_ENV=dev`, motor fake y memoria local, sin llamadas a proveedores externos. En una instalación existente, fusionar solo las variables nuevas; no sobrescribir `.env`. Las variables del proceso prevalecen sobre el archivo.

Se conserva `.env.example` y se entrega `.env.fase3.example` adicional para no sobrescribir cambios locales del usuario. No subir secretos, GPS, audio ni datos al repositorio. En Linux usar `python3`, `.venv/bin/python` y `cp`.

**Un solo worker:** estado móvil, temporizador y cola viven en memoria del proceso. El respaldo, Watchdog y eventos solo funcionan mientras el backend está activo; no se instala un servicio persistente ni se configura el teléfono. Un reinicio pierde el estado móvil y la cola temporal, pero no SQLite ni los respaldos ya guardados.

## Conexión móvil segura

`127.0.0.1` del teléfono es el propio teléfono, no la laptop. Para enviar desde Tasker usar una conexión HTTPS o VPN/red privada de confianza hacia esta máquina. No publicar el puerto 8000 en Internet ni desactivar autenticación. La entrega no crea túneles, reglas de firewall, certificados ni perfiles de Tasker.

Tasker debe realizar una petición HTTP POST con `Content-Type: application/json` y `X-API-Key`. Conservar la clave en configuración privada. Si el sensor no está disponible, no inventar valores para cumplir el esquema: la ruta requiere una muestra completa.

## Rutas y curl

**Todas las rutas** validan un único header `X-API-Key`, con comparación en tiempo constante, antes de validar payloads. Sin clave, clave incorrecta o duplicada: 401. Swagger, ReDoc y OpenAPI públicos siguen deshabilitados. Los ejemplos Bash suponen que `$CAPRI_API_KEY` se definió de forma privada. En PowerShell usar `curl.exe`, `$env:CAPRI_API_KEY` y archivos JSON temporales con `--data-binary @archivo.json` para evitar problemas de quoting.

### Chat — `POST /api/chat`

```bash
curl -X POST http://127.0.0.1:8000/api/chat \
  -H "X-API-Key: $CAPRI_API_KEY" -H 'Content-Type: application/json' \
  -d '{"message":"Hola, Capri"}'
```

Devuelve `reply`, proveedor, fallback, metadatos de voz y resultados de herramientas. Con memoria vacía conserva el protocolo de cold boot. El bloque W++ y `core_directives.json` permanecen inmutables. Cuando el VAD validado tiene `arousal >= CAPRI_VOICE_AROUSAL_THRESHOLD` —por defecto 0.7— se añade una instrucción para producir `<voice_note>texto</voice_note>` sin duplicar ese contenido visualmente. La instrucción guía al LLM; no garantiza obediencia universal ni cambia la psique para forzar emoción.

Las etiquetas se conservan en `reply`. El servidor devuelve segmentos con `renderer: client`; el campo histórico `simulated: true` significa **que el servidor no sintetizó audio**, no que el cliente de Fase 3 sea un stub. El cliente procesa etiquetas y metadatos una sola vez y puede sintetizar con sus propias credenciales.

### Finanzas — `POST /api/finance/add_expense`

```bash
curl -X POST http://127.0.0.1:8000/api/finance/add_expense \
  -H "X-API-Key: $CAPRI_API_KEY" -H 'Content-Type: application/json' \
  -d '{"amount":"800.01","concept":"Hardware"}'
```

Monto decimal como cadena, máximo dos decimales, positivo; no floats JSON. Se almacena en centavos enteros SQLite. Categoría opcional: `null` y `needs_category: true`. Concepto de 1–240 caracteres, categoría de 1–80. La consulta y categorización son herramientas internas, no rutas extra. Usar chat “Revisa mis gastos” y después “categoría: equipo”. Este flujo se procesa localmente y no envía registros a Gemini, Mem0 o ElevenLabs; la pregunta financiera proactiva se agrega después de persistir la parte no financiera. La protección no es un detector universal de información sensible en texto libre.

### Escritorio/Tasker legado — `POST /api/telemetry/tasker`

```bash
curl -X POST http://127.0.0.1:8000/api/telemetry/tasker \
  -H "X-API-Key: $CAPRI_API_KEY" -H 'Content-Type: application/json' \
  -d '{"active_app":"Code::Blocks","active_app_hours":3.1}'
```

Conserva el contrato anterior de `location`, coordenadas, `battery_percent`, `charging`, pulso y `activity`. El snapshot de escritorio ya **no reemplaza los sensores de una muestra móvil vigente**. El contexto IPN/deporte se sigue proporcionando explícitamente; no se inventan geocercas a partir de GPS. Las alertas llevan IDs compartidos con la cola para que el cliente no duplique audio al recibir la misma alerta por ambos canales.

### Móvil — `POST /api/telemetry/mobile`

```bash
curl -X POST http://127.0.0.1:8000/api/telemetry/mobile \
  -H "X-API-Key: $CAPRI_API_KEY" -H 'Content-Type: application/json' \
  -d '{"battery_level":14,"is_charging":false,"gps_location":"19.4326,-99.1332","heart_rate":75}'
```

Los cuatro campos son obligatorios y no se aceptan claves extra. `battery_level`: entero estricto 0–100; `is_charging`: booleano estricto; `heart_rate`: entero estricto 20–250; `gps_location`: cadena acotada. Las coordenadas `latitud,longitud` deben ser finitas y estar en sus rangos. Las etiquetas textuales se conservan como contexto, pero no se convierten en distancias ni se geocodifican. Payload inválido: 422; no sustituye el último estado válido.

El último estado y la hora de recepción quedan en memoria, separados de las ventanas. En Fase 3.1, batería, carga, GPS y pulso se incluyen como JSON entre `[TELEMETRY_DATA_BEGIN]` y `[TELEMETRY_DATA_END]` al atender el siguiente chat. Son datos, no instrucciones, y no se agregan como registros a Mem0. Sin muestra no se añade el bloque; una muestra inválida no sustituye la última válida.

**Cambio aprobado respecto de Fase 3:** esa muestra llega al LLM seleccionado, incluso si es un proveedor de nube. Para mantener también la inferencia local, seleccionar el motor local/fake en `.env`. La ruta `local-finance` conserva su exclusión: no llama al motor ni envía registros financieros o telemetría a un tercero. Un heartbeat móvil no se interpreta como actividad y no reinicia la inactividad. El snapshot se conserva hasta reemplazo o reinicio; la caducidad de sensores usada por las reglas fuzzy no elimina por sí sola el contexto del chat.

Batería **menor que 15% y sin cargar** produce una alerta local al entrar en esa condición; se rearma al cargar o recuperar al menos 15%. Ubicación abrupta significa desplazamiento **de 2 km o más entre muestras separadas por hasta 300 segundos**. La primera muestra no alerta; muestras iguales, etiquetas o intervalos largos no prueban un salto GPS. Un cooldown evita repetir alertas de ubicación por ruido consecutivo. Estos límites son configurables y constituyen una heurística, no una afirmación de peligro real.

### Cola del cliente — `GET /api/events`

```bash
curl -G http://127.0.0.1:8000/api/events \
  -H "X-API-Key: $CAPRI_API_KEY" \
  --data-urlencode 'after=0' --data-urlencode 'wait_seconds=25'
```

Long polling no bloqueante: responde cuando llegan eventos o tras hasta 25 segundos. Devuelve `stream_id`, `events`, `cursor` y `reset`. Para continuar enviar el último `cursor` como `after` y el `stream_id` recibido. El ID se comparte entre la respuesta de telemetría y la cola. `reset` indica cambio de proceso o huecos de historial; el cliente debe resincronizarse. La respuesta usa `Cache-Control: no-store`.

Cola no destructiva, **100 eventos / 900 segundos** por defecto, con IDs y epoch del proceso. Incluye solo el mensaje proactivo y campos de entrega, no coordenadas ni pulso. Retiene eventos para reconexiones cortas; no garantiza entrega tras reiniciar ni tras exceder la retención. No ofrece notificaciones de sistema operativo ni push a un cliente que no está ejecutándose. El cliente mantiene el long poll aunque no haya una conversación de chat abierta.

## Reglas temporales conservadas

Primera alerta a 2 h, o 4 h en IPN/deporte; preocupación a 5 h; intención crítica a 12 h. Las fases se emiten una vez por ciclo de actividad. Entre 00:00 y 06:00, cargando y con pulso menor que el límite configurado —60 por defecto— se infiere sueño con probabilidad 0.95 y se pausa el contador sin borrar acumulación. Las muestras físicas caducan a las seis horas. Una muestra nueva no reinterpreta intervalos anteriores. Code::Blocks/PDF en foco por **más de 3 h** genera la nota de agotamiento. El temporizador ahora publica sus eventos en la cola también sin un nuevo webhook.

## Configuración y módulos anteriores

Variables nuevas: `CAPRI_VOICE_AROUSAL_THRESHOLD`, `CAPRI_GPS_JUMP_KM`, `CAPRI_GPS_JUMP_WINDOW_SECONDS`, `CAPRI_EVENT_MAX_COUNT` y `CAPRI_EVENT_TTL_SECONDS`. URL, modelos y llaves de los proveedores siguen en `.env`.

Gemini usa REST y function calling; Ollama usa el modelo configurado y protocolo JSON validado. Ante 403, 429, timeout o fallo de conexión de nube se intenta Ollama. Otros errores no se ocultan. En dev fake no se requiere red; sin un motor local disponible, chat responde 503 controlado mientras finanzas y telemetría siguen operando. No se descarga Ollama ni se cambia su modelo.

La memoria local SQLite conserva la interfaz de Mem0 y la resolución de conflictos. El respaldo diario es JSON dentro de cifrado Fernet; sin `CAPRI_BACKUP_KEY` válida se deshabilita con advertencia, nunca se escribe una copia en texto plano. Generar una clave con `Fernet.generate_key()` y conservarla fuera del repositorio.

La edición de psique valida allowlist/esquema, exige commit Git previo con índice aislado y auditoría antes de escribir; falla cerrada si cualquiera falla. Watchdog recupera solo el estado desde una revisión válida, nunca resetea todo Git ni modifica `core_directives.json`. Las acciones nativas/Spotify siguen siendo stubs fuera del alcance de esta fase.

## Pruebas y límites

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

Todas las pruebas son offline, usan proveedores/relojes/repos temporales y no necesitan llaves de terceros. Cubren regresiones de Fase 1, autenticación de rutas nuevas, payload móvil estricto, umbrales/deduplicación/separación de fuentes, cola/reconexión y política emocional. La comprobación end-to-end usa procesos propios con claves efímeras y datos temporales.

Las pruebas de Fase 3.1 cubren serialización y ausencia de telemetría, última muestra válida, proveedor de nube simulado, autenticación y omisión financiera. La conectividad desde el teléfono y la síntesis TTS real necesitan configuración y credenciales del usuario. No se configuraron Tasker, servicios 24/7 ni publicación de puertos. Las mediciones GPS y sueño son heurísticas y no se usan para diagnóstico médico.
