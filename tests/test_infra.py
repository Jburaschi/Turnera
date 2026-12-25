"""Cola de tareas (Redis/RQ) e imágenes en bucket (S3/R2), con reemplazos
falsos de Redis y S3: no hace falta tener ninguno de los dos instalado."""
import io, os, re, shutil, sqlite3, subprocess, sys, tempfile
from datetime import datetime, timedelta
from app import create_app
from app.extensions import db, limiter
from app.models import *
from app import tasks
from app.services import storage, email_service
from app.services import google_calendar as gc
app = create_app(); limiter.enabled = False
res = []
def ok(n, c): res.append(bool(c)); print(('PASS ' if c else 'FAIL ') + n)
def tok(c, url): return re.search(r'name="csrf_token" value="([^"]+)"', c.get(url).get_data(as_text=True)).group(1)

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 64

# ── Reemplazos ────────────────────────────────────────────────────────────────
class FakeQueue:
    def __init__(self): self.jobs = []; self.fail = False
    def enqueue(self, func, *args, **kw):
        if self.fail: raise ConnectionError('redis caído')
        self.jobs.append((func, args, kw))
    count = property(lambda self: len(self.jobs))
    class failed_job_registry: count = 0

class FakeS3:
    def __init__(self): self.objects = {}; self.fail = False
    def put_object(self, Bucket, Key, Body, ContentType, CacheControl):
        if self.fail: raise ConnectionError('bucket caído')
        self.objects[(Bucket, Key)] = (Body, ContentType)
    def generate_presigned_url(self, op, Params, ExpiresIn):
        return f"https://firmado.example/{Params['Key']}?exp={ExpiresIn}"

q = FakeQueue()
real_get_queue = tasks.get_queue

print('— Cola de tareas')
with app.test_request_context():
    ok('sin USE_TASK_QUEUE no hay cola', tasks.get_queue() is None and tasks.queue_status() == {'enabled': False})
    app.config.update(USE_TASK_QUEUE=True, REDIS_URL='redis://localhost:6379/0')
    tasks.get_queue = lambda app=None: q
    app.config['MAIL_USERNAME'] = 'x@x.com'     # simula mail configurado
    email_service._send('Hola', ['a@x.com'], 'cuerpo')
    ok('con cola, el mail se encola (no se manda en el pedido)', len(q.jobs) == 1 and q.jobs[0][0] is tasks.deliver_email_job and q.jobs[0][1] == ('Hola', ['a@x.com'], 'cuerpo'))
    ok('se encola con reintentos', q.jobs[0][2].get('retry') is not None and q.jobs[0][2]['retry'].max == 3)
    sent = []
    orig = email_service.deliver_or_raise
    email_service.deliver_or_raise = lambda app_, s, r, b: sent.append((s, r))
    tasks.deliver_email_job('Hola', ['a@x.com'], 'cuerpo')
    ok('el worker manda el mail', sent == [('Hola', ['a@x.com'])])
    def boom(*a): raise OSError('smtp caído')
    email_service.deliver_or_raise = boom
    try:
        tasks.deliver_email_job('Hola', ['a@x.com'], 'cuerpo'); raised = False
    except OSError:
        raised = True
    ok('si el SMTP falla, la tarea falla (RQ la reintenta)', raised)
    # Redis caído: se manda igual en un hilo
    q.fail = True; pool_calls = []
    orig_submit = email_service._mail_pool.submit
    email_service._mail_pool.submit = lambda *a: pool_calls.append(a)
    email_service._send('Hola', ['a@x.com'], 'cuerpo')
    ok('si Redis no responde, el mail sale igual sin cola', len(pool_calls) == 1)
    email_service._mail_pool.submit = orig_submit; email_service.deliver_or_raise = orig; q.fail = False
    ok('el estado de la cola se ve en /health', tasks.queue_status()['enabled'] is True)
    app.config['MAIL_USERNAME'] = ''

# Google Calendar con cola
calls = []
class _Exec:
    def __init__(self, kind, kw): self.kind, self.kw = kind, kw
    def execute(self): calls.append(self.kind); return {'id': 'ev1'}
class _Events:
    def insert(self, **kw): return _Exec('insert', kw)
    def patch(self, **kw): return _Exec('patch', kw)
    def delete(self, **kw): return _Exec('delete', kw)
class _Svc:
    def events(self): return _Events()
gc.build = lambda *a, **kw: _Svc()
with app.app_context():
    co = Company.query.filter_by(slug='pepito').first(); co.plan_name = 'PRO'; co.plan_status = 'ACTIVE'; co.trial_expires_at = None
    db.session.add(GoogleCalendarConnection(company_id=co.id, enabled=True, refresh_token='r', access_token='a'))
    ap = Appointment.query.filter_by(company_id=co.id).first(); ap.status = 'BOOKED'; ap.google_event_id = None
    db.session.commit(); AP = ap.id
with app.test_request_context():
    q.jobs.clear()
    ap = db.session.get(Appointment, AP)
    gc.ensure_google_event_for_appointment(ap)
    ok('con cola, Google Calendar se encola (el cliente no espera a Google)', calls == [] and q.jobs and q.jobs[-1][1] == ('ensure', AP))
    tasks.google_event_job('ensure', AP)
    ok('el worker crea el evento', calls == ['insert'] and db.session.get(Appointment, AP).google_event_id == 'ev1')
    q.jobs.clear(); ap = db.session.get(Appointment, AP)
    gc.delete_google_event_for_appointment(ap)
    tasks.google_event_job(*q.jobs[-1][1])
    ok('el worker borra el evento', calls[-1] == 'delete' and db.session.get(Appointment, AP).google_event_id is None)
    q.jobs.clear()
    gc.delete_google_event_for_appointment(db.session.get(Appointment, AP))
    ok('sin evento no encola nada', q.jobs == [])
    tasks.google_event_job('ensure', 999999)
    ok('un turno que ya no existe no rompe el worker', True)
tasks.get_queue = real_get_queue
app.config.update(USE_TASK_QUEUE=False, REDIS_URL=None)

with app.app_context():
    from rq import SimpleWorker
    ok('el worker de RQ se puede armar', issubclass(SimpleWorker, object))

print('— Imágenes')
s3 = FakeS3()
a = app.test_client()
a.post('/admin/login', data={'email': 'admin@pepito.com', 'password': 'admin123', 'csrf_token': tok(a, '/admin/login')})
def upload_logo():
    t = tok(a, '/admin/pepito?section=company')
    with app.app_context():
        c = Company.query.filter_by(slug='pepito').first()
        data = {'csrf_token': t, 'name': c.name, 'logo': (io.BytesIO(PNG), 'logo.png')}
    a.post('/admin/pepito/company', data=data, content_type='multipart/form-data')
    with app.app_context():
        return UploadedImage.query.order_by(UploadedImage.id.desc()).first()

img = upload_logo()
ok('sin bucket, la imagen queda en la base como siempre', img and img.data == PNG and img.storage_key is None)
r = a.get(f'/media/{img.id}')
ok('y /media la sirve directo', r.status_code == 200 and r.data == PNG)
DB_IMG = img.id

os.environ.update(S3_BUCKET='turnex-test', S3_PUBLIC_URL='https://img.ejemplo.com/')
app.extensions['turnex_s3'] = s3
img = upload_logo()
ok('con bucket, la imagen va al bucket y no a la base', img.storage_key and img.data is None and ('turnex-test', img.storage_key) in s3.objects)
ok('la ruta del bucket va por negocio', img.storage_key.startswith(f'companies/{img.company_id}/') and img.storage_key.endswith('.png'))
with app.app_context():
    ok('el logo del negocio apunta a /media/<id>', Company.query.filter_by(slug='pepito').first().logo_url == f'/media/{img.id}')
r = a.get(f'/media/{img.id}')
ok('/media redirige a la dirección pública del bucket', r.status_code == 301 and r.headers['Location'] == f'https://img.ejemplo.com/{img.storage_key}')
os.environ['S3_PUBLIC_URL'] = ''
r = a.get(f'/media/{img.id}')
ok('bucket privado: redirige a un link firmado temporal', r.status_code == 302 and 'firmado.example' in r.headers['Location'] and 'private' in r.headers['Cache-Control'])
s3.fail = True
img = upload_logo()
ok('si el bucket falla, la imagen se guarda en la base (no se pierde)', img.data == PNG and img.storage_key is None)
s3.fail = False
r = a.get(f'/media/{DB_IMG}')
ok('las imágenes viejas de la base se siguen viendo', r.status_code == 200 and r.data == PNG)

with app.app_context():
    out = storage.move_images_to_bucket(batch_size=1, log=lambda m: None)
    left = UploadedImage.query.filter(UploadedImage.storage_key.is_(None)).count()
    moved = db.session.get(UploadedImage, DB_IMG)
    ok(f'"imagenes mover" pasa las de la base al bucket ({out})', out['moved'] == 2 and left == 0 and moved.data is None and s3.objects[('turnex-test', moved.storage_key)][0] == PNG)
    ok('correrlo de nuevo no hace nada', storage.move_images_to_bucket(log=lambda m: None)['moved'] == 0)
for k in ('S3_BUCKET', 'S3_PUBLIC_URL'): os.environ.pop(k, None)
app.extensions.pop('turnex_s3', None)

print('— Migración 0001 → 0002 con datos')
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
tmp = tempfile.mkdtemp(); path = os.path.join(tmp, 'old.db')
code_0001 = ("import app as p; p.init_schema=lambda: None; p.seed_if_empty=lambda: None\n"
             "from flask_migrate import upgrade\nfrom app.schema import MIGRATIONS_DIR\n"
             "a=p.create_app()\nwith a.app_context(): upgrade(directory=MIGRATIONS_DIR, revision='0001')")
env = dict(os.environ, DATABASE_URL='sqlite:///' + path, PYTHONPATH=root)
subprocess.run([sys.executable, '-c', code_0001], cwd=root, env=env, check=True, capture_output=True)
c = sqlite3.connect(path)
c.execute("insert into company (id, slug, name, timezone, onboarding_step, plan_name, plan_status, trial_warning_sent, active, brand_color, created_at) values (1,'vieja','Vieja','America/Argentina/Buenos_Aires',1,'BASE','ACTIVE',0,1,'#000','2026-01-01')")
c.execute("insert into uploaded_image (id, company_id, mime_type, data, created_at) values (7, 1, 'image/png', ?, '2026-01-01')", (PNG,))
c.commit(); c.close()
r = subprocess.run([sys.executable, '-c', 'from app import create_app; create_app()'], cwd=root, env=env, capture_output=True, text=True)
c = sqlite3.connect(path)
from alembic.script import ScriptDirectory
from app.schema import MIGRATIONS_DIR
with app.app_context():
    head = ScriptDirectory.from_config(app.extensions['migrate'].migrate.get_config(MIGRATIONS_DIR)).get_current_head()
ok(f'una base en 0001 se migra sola al arrancar (hasta {head})', r.returncode == 0 and c.execute('select version_num from alembic_version').fetchone()[0] == head)
ok('la imagen vieja sigue intacta', c.execute('select data, storage_key from uploaded_image where id=7').fetchone() == (PNG, None))
ok('la empresa sigue intacta', c.execute("select name from company where slug='vieja'").fetchone() == ('Vieja',))
c.close(); shutil.rmtree(tmp, ignore_errors=True)

print('RESULTADO', 'TODO OK' if all(res) else f'{res.count(False)} FALLAS')
