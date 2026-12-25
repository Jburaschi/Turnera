# Turnex — turnera online multiempresa

Aplicación Flask para que negocios de Argentina publiquen su agenda y sus
clientes reserven turnos desde un link propio (`/<slug>`).

- **Plataforma** (`/platform/login`): alta de empresas, planes y pagos.
- **Panel de la empresa** (`/admin/login`): agenda, clientes, prestaciones,
  profesionales, horarios, bloqueos, pagos, equipo e integraciones.
- **Clientes** (`/<slug>`): reservan como invitados o con cuenta, y cancelan o
  reprograman desde el link que reciben por mail.

La app funciona solo en hora de Argentina (`America/Argentina/Buenos_Aires`).

---

## Ejecutar en local

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python3 run.py
```

Con la base vacía se crean datos de demo:

| Qué | Dónde | Usuario |
|---|---|---|
| Página pública | http://127.0.0.1:5000/pepito | — |
| Panel empresa | http://127.0.0.1:5000/admin/login | `admin@pepito.com` / `admin123` |
| Cliente demo | http://127.0.0.1:5000/pepito/customer/login | `lucia@demo.com` / `cliente123` |
| Plataforma | http://127.0.0.1:5000/platform/login | ver abajo |

El usuario de plataforma se crea con `PLATFORM_ADMIN_EMAIL` y
`PLATFORM_ADMIN_PASSWORD`. Si no están definidas, se usa `owner@turnex.com` con
una contraseña al azar que se imprime **una sola vez** en el log de arranque.

### Panel de plataforma (dueño de Turnex)

En `/platform/login`. Desde ahí:

- **Empresas**: buscador (nombre, link, email, teléfono), filtros (en prueba,
  prueba por vencer, vencida, activas, suspendidas, ocultas) y uso de cada una
  (turnos del mes, profesionales, clientes, usuarios).
- **Entrar**: abre el panel del negocio como su dueño, para dar soporte sin
  pedirle la contraseña. Abajo aparece "Volver a plataforma". Lo que se cambie
  ahí se guarda de verdad y queda registrado en **Actividad** (y en el historial
  del turno figura como "Plataforma (tu email)").
- **Editar**: plan (BASE/PRO/PREMIUM), estado (Prueba/Activo/Suspendido), días
  de prueba, datos del dueño, usuarios del panel y pagos recibidos.
- **Pedidos de plan y bajas** que hacen los negocios desde "Mi plan".
- **Clientes**: los clientes registrados de todas las empresas, con búsqueda por
  nombre, email, teléfono, DNI o negocio. Se editan directo (datos, notas,
  contraseña) o se abren en su negocio.
- **Turnos**: los turnos de todas las empresas (incluye invitados), con filtros
  por fecha, negocio, estado y cliente, y acceso a la agenda de ese día.
- **Actividad**: registro de todo lo que hacen los usuarios de plataforma, en
  este panel y dentro de los negocios. No guarda contraseñas.
- **Mi cuenta y usuarios**: cambiar tu contraseña y agregar o desactivar otros
  usuarios de plataforma.

Los links de negocio que chocan con páginas del sistema (`admin`, `platform`,
`registrar`, `api`, etc.) están reservados y no se pueden usar.

La empresa demo `pepito` (con `admin123`) se crea solo fuera de producción.
Con `FLASK_ENV=production` no se crea, salvo que definas `SEED_DEMO=1`
(útil en un ambiente de pruebas). Si tu base de producción se creó antes de
este cambio, ya tiene `pepito`: desactivala desde Plataforma.

---

## Variables de entorno

| Variable | Obligatoria | Para qué |
|---|---|---|
| `FLASK_ENV` | Sí, en producción: `production` | Activa cookies seguras, HTTPS, confianza en el proxy y exige `SECRET_KEY`. |
| `SECRET_KEY` | Sí, en producción | Firma de sesiones. Generala con `python3 -c "import secrets; print(secrets.token_hex(32))"`. |
| `DATABASE_URL` | Sí, en producción | Postgres (`postgres://…` o `postgresql://…`). Sin ella usa SQLite en `instance/turnex.db`. |
| `PLATFORM_ADMIN_EMAIL` / `PLATFORM_ADMIN_PASSWORD` | Recomendadas | Usuario de plataforma inicial (solo se usa si todavía no existe ninguno). |
| `MAIL_USERNAME` / `MAIL_PASSWORD` | Para enviar mails | Sin `MAIL_USERNAME` **no sale ningún mail**: solo se escriben en el log. |
| `MAIL_SERVER` / `MAIL_PORT` / `MAIL_USE_TLS` | Según el proveedor | Por defecto `smtp.gmail.com`, `587`, `true`. |
| `MAIL_DEFAULT_SENDER` | Recomendada | Remitente, ej. `Turnex <turnos@tudominio.com>`. |
| `CRON_SECRET` | Para recordatorios | Token del endpoint de recordatorios (ver abajo). |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | Para Google Calendar | Credenciales OAuth (ver abajo). |
| `GOOGLE_REDIRECT_URI` | Opcional | Fija la URL de retorno de Google. Por defecto `https://<tu-dominio>/admin/integrations/google/callback`. |
| `SEED_DEMO` | Opcional | `1` crea la empresa demo `pepito` aunque sea producción (solo para staging). |
| `TRUSTED_PROXIES` | Opcional | Cantidad de proxies delante de la app. Por defecto `1` en producción (Railway/Render) y `0` en local. |
| `REDIS_URL` | Opcional | Redis para el límite de intentos (login, reservas) y para la cola de tareas. Sin Redis el límite vive en la memoria del proceso. |
| `USE_TASK_QUEUE` | Opcional | `1` manda los mails y Google Calendar a la cola de Redis (ver "Cola de tareas"). Activalo **solo** con el worker corriendo. |
| `S3_BUCKET` | Opcional | Bucket donde guardar las imágenes (ver "Imágenes"). Sin esto, van a la base como siempre. |
| `S3_ENDPOINT_URL` | Con R2/B2 | Ej. R2: `https://<id-de-cuenta>.r2.cloudflarestorage.com`. Con Amazon S3 dejalo vacío. |
| `S3_ACCESS_KEY_ID` / `S3_SECRET_ACCESS_KEY` | Con bucket | Credenciales con permiso de escritura en el bucket. |
| `S3_REGION` | Opcional | Por defecto `auto` (R2). Con Amazon S3, la región del bucket (ej. `sa-east-1`). |
| `S3_PUBLIC_URL` | Recomendada | Dirección pública del bucket (ej. `https://img.tudominio.com`). Sin ella, cada imagen se sirve con un link firmado que dura una hora. |
| `WEB_CONCURRENCY` / `GUNICORN_THREADS` | Opcional | Procesos e hilos de gunicorn (por defecto `1` y `8`). Con más de un proceso, configurá `REDIS_URL` para que el límite de intentos sea compartido. |

---

## Mails

La app manda mails de confirmación, cancelación, reprogramación,
recordatorio, recuperación de contraseña, bienvenida y aviso de fin de prueba.
Se envían en segundo plano: si el servidor de mail falla o tarda, la reserva no
se ve afectada y el error queda en el log.

Si en producción falta `MAIL_USERNAME`, al arrancar aparece en el log:
`MAIL_USERNAME no está configurado: NO se envían mails`.

Opciones de proveedor (todas por SMTP, puerto 587 con TLS):

| Proveedor | `MAIL_SERVER` | `MAIL_USERNAME` | `MAIL_PASSWORD` |
|---|---|---|---|
| Brevo (plan gratis) | `smtp-relay.brevo.com` | tu login SMTP de Brevo | tu clave SMTP |
| Resend (plan gratis) | `smtp.resend.com` | `resend` | tu API key |
| Gmail (solo para probar) | `smtp.gmail.com` | tu cuenta de Gmail | una *contraseña de aplicación* (requiere verificación en 2 pasos) |

Gmail tiene un límite de unos 500 mails por día y sus envíos suelen caer en
spam. Para producción conviene Brevo o Resend con **tu dominio verificado** y
`MAIL_DEFAULT_SENDER` con una dirección de ese dominio.

---

## Google Calendar

Sincroniza los turnos de un negocio con su Google Calendar: se crean, mueven y
borran eventos automáticamente. La API de Google Calendar es gratuita.

### 1. Configurar Google Cloud (una sola vez, para toda la plataforma)

1. Entrá a <https://console.cloud.google.com> y creá un proyecto (ej. "Turnex").
2. **APIs y servicios → Biblioteca** → buscá **Google Calendar API** → **Habilitar**.
3. **Pantalla de consentimiento de OAuth**:
   - Tipo de usuario: **Externo**.
   - Nombre de la app, email de soporte y dominio de tu sitio (también la URL
     de `/privacidad` y `/terminos`).
   - Permisos (scopes): agregá `https://www.googleapis.com/auth/calendar.events`.
   - Mientras esté en modo **Prueba**, agregá como *usuarios de prueba* los
     Gmail de los negocios que se van a conectar.
4. **Credenciales → Crear credenciales → ID de cliente de OAuth**:
   - Tipo: **Aplicación web**.
   - *URI de redireccionamiento autorizados*: agregá **una sola** URL:
     `https://<tu-dominio>/admin/integrations/google/callback`
     (es la misma para todos los negocios).
5. Copiá el *ID de cliente* y el *Secreto* en `GOOGLE_CLIENT_ID` y
   `GOOGLE_CLIENT_SECRET` y redeployá.

> **Modo Prueba vs. producción:** en modo Prueba solo pueden conectarse hasta
> 100 usuarios de prueba y **la conexión se corta a los 7 días** (hay que volver
> a conectar). Para uso real, en la pantalla de consentimiento elegí
> **Publicar app** y completá la verificación de Google (gratis, pero tarda
> días o semanas porque `calendar.events` es un permiso sensible).

### 2. Habilitarlo para un negocio

Google Calendar está disponible para negocios con plan **PRO** o **PREMIUM** y
estado **ACTIVE**. Cuando un negocio paga, desde **Plataforma** cambiale el plan
y el estado. Después, el dueño entra a **Panel → Integraciones → Google Calendar
→ Conectar** y autoriza con su cuenta de Google.

Si Google falla o tarda, la reserva sigue funcionando: el error queda en el log
con el texto `Google Calendar: no se pudo …`.

---

## Recordatorios automáticos

Se envía un recordatorio 24 horas antes de cada turno. Configurá `CRON_SECRET`
y un cron que llame **cada hora** al endpoint:

```bash
# token por cabecera (recomendado: no queda en los logs de URLs)
curl -s -X POST -H "X-Cron-Token: $CRON_SECRET" https://tu-dominio/internal/cron/reminders

# o por query string
curl -s -X POST "https://tu-dominio/internal/cron/reminders?token=$CRON_SECRET"
```

- En **Railway**: Settings → Cron Jobs → `0 * * * *`.
- En **Render**: Cron Jobs, con el mismo comando.

Busca turnos activos que empiezan dentro de 23 a 25 horas (hora de Argentina),
les manda el mail si hay email y los marca para no repetir. Devuelve un JSON con
`sent`, `skipped` y `errors`. `/internal/cron/health` responde sin token.

---

## Notas de despliegue

- Detrás del proxy de Railway/Render la app necesita `FLASK_ENV=production`
  para reconocer HTTPS. Sin eso, la conexión con Google Calendar falla y los
  links de los mails salen con `http://`.
- Al arrancar se crea un índice único que impide dos turnos activos del mismo
  profesional a la misma hora. Si ya existen turnos duplicados, el log lo avisa
  (`No se pudo crear el índice uq_appointment_employee_start_booked`): resolvé
  esos turnos y reiniciá.
- Al arrancar, la app deja la base al día sola con las migraciones de Alembic
  (ver "Cambios en la base de datos" más abajo).
- Al arrancar también se crean los índices de rendimiento que falten. Con
  tablas muy grandes en Postgres conviene crearlos antes a mano con
  `CREATE INDEX CONCURRENTLY` (los nombres están en `PERFORMANCE_INDEXES`, al
  final de `app/models.py`) para no frenar las escrituras mientras se crean.
- La conexión a Postgres revisa cada conexión antes de usarla
  (`pool_pre_ping`): así Neon puede "dormir" la base sin que la primera visita
  dé error.
- **Feriados nacionales**: salen de la librería `holidays` (sin internet).
  Cuando el gobierno anuncia los feriados trasladables o turísticos de un año,
  actualizá su versión en `requirements.txt`. Cada negocio puede abrir un
  feriado desde Bloqueos.

## Cola de tareas (Redis)

Por defecto, los mails salen en un hilo del proceso web y Google Calendar se
sincroniza en el momento, mientras el cliente espera. Para crecer conviene
pasarlos a una **cola en Redis** que procesa un **worker** aparte:

- el cliente no espera a Google ni al servidor de mail;
- si algo falla se reintenta solo (a los 30 s, 2 min y 10 min);
- un redeploy no pierde los mails pendientes.

Cómo activarla:

1. Agregá un Redis (en Railway: **New → Database → Redis**) y poné su URL en
   `REDIS_URL` en la app web.
2. Creá un **segundo servicio** con el mismo repositorio y las mismas variables,
   con el comando de inicio `python worker.py` (es el `worker:` del Procfile).
   En Render: **New → Background Worker**.
3. Con el worker andando, poné `USE_TASK_QUEUE=1` en los dos servicios.

`/internal/cron/health` muestra el estado de la cola (`pending` = tareas
esperando, `failed` = fallaron después de todos los reintentos). Si Redis deja
de responder, la app vuelve sola a mandar los mails sin cola.

Con la cola activa ya podés subir `WEB_CONCURRENCY` (varios procesos web): el
límite de intentos y las tareas se comparten por Redis.

---

## Imágenes (S3 / Cloudflare R2)

Por defecto los logos y fotos se guardan en la base de datos. Con muchos
negocios conviene un almacenamiento de archivos: la base no crece y las
imágenes las sirve el almacenamiento, no la app. Sirve cualquiera compatible
con S3; **Cloudflare R2** no cobra la transferencia.

1. Creá el bucket (en R2: **R2 → Create bucket**) y un token de API con
   permiso de lectura y escritura en ese bucket.
2. Para que las imágenes se vean sin pasar por la app, habilitá el acceso
   público del bucket (en R2: **Settings → Public access**, mejor con un
   dominio propio) y poné esa dirección en `S3_PUBLIC_URL`.
3. Configurá `S3_BUCKET`, `S3_ENDPOINT_URL`, `S3_ACCESS_KEY_ID` y
   `S3_SECRET_ACCESS_KEY` y redeployá. Desde ahí, lo que se suba va al bucket.
4. Pasá al bucket las imágenes que ya estaban en la base:

```bash
flask --app app:create_app imagenes estado   # cuántas hay en cada lado
flask --app app:create_app imagenes mover    # se puede cortar y volver a correr
```

Los links de las imágenes no cambian (siguen siendo `/media/<id>`): la app
redirige al bucket. Si el bucket falla al subir una imagen, se guarda en la
base para no perderla.

---

## Cambios en la base de datos

El esquema se maneja con **Alembic** (Flask-Migrate). Las migraciones están en
`migrations/versions/` y se aplican solas al arrancar la app:

- Base vacía: se crean todas las tablas y se marca con la última migración.
- Base de antes de Alembic (la que ya tenías): se le agrega lo que falte, se
  marca con la migración inicial `0001` y se aplican las siguientes. No se
  borra ni se modifica ningún dato.
- En Postgres, si arrancan varios procesos a la vez, solo uno migra y el
  resto espera.

Para cambiar un modelo (agregar una columna, una tabla, un índice):

```bash
# 1. cambiá app/models.py
# 2. generá la migración (con DATABASE_URL apuntando a una base al día)
flask --app app:create_app db migrate -m "agrega X a turnos"
# 3. revisá el archivo nuevo en migrations/versions/ y subilo con el cambio
```

Al desplegar, la app aplica la migración al arrancar. A mano:
`flask --app app:create_app db upgrade`. Para ver en qué versión está una base:
`flask --app app:create_app db current`.

---

## Estructura del código

| Dónde | Qué |
|---|---|
| `app/blueprints/admin/` | Panel del negocio, dividido por tema: `dashboard.py` (la pantalla), `sections.py` (datos de cada sección; solo se calcula la que se muestra), `agenda.py`, `catalog.py` (prestaciones y profesionales), `customers.py`, `business.py`, `integrations.py`, `account.py` y `helpers.py`. |
| `app/templates/admin/sections/` | Una plantilla por sección del panel; `admin_dashboard.html` es solo el marco (menú y barra superior). |
| `app/services/availability.py` | Horarios libres. Carga turnos, bloqueos y reservas temporales de todo el rango (un día o un mes) en 3 consultas y los cruza en memoria. |
| `app/schema.py` + `migrations/` | Creación y migración de la base. |
| `app/tasks.py` + `worker.py` | Cola de tareas en Redis (mails y Google Calendar) y su worker. |
| `app/services/storage.py` + `app/cli.py` | Imágenes en la base o en un bucket S3/R2, y el comando `imagenes`. |
| `app/models.py` | Modelos e índices de rendimiento (`PERFORMANCE_INDEXES`). |

---

## Pruebas automáticas

```bash
pip install -r requirements.txt -r requirements-dev.txt
python tests/run_all.py            # todas (≈1 minuto)
python tests/run_all.py feriados   # solo las que contienen "feriados"
```

Cada prueba usa una base SQLite temporal con el negocio demo, así que no toca
ninguna base real. Correlas antes de cada despliegue.
