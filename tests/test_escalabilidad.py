"""Rendimiento y escala: cantidad de consultas, disponibilidad cargada de una
vez, buscador de clientes, paginación de la plataforma y migraciones."""
import re
from datetime import date, datetime, time, timedelta
from sqlalchemy import event, inspect, text
from app import create_app
from app.extensions import db, limiter
from app.models import *
from app.services import availability as av
from app.timeutils import today_ar
app = create_app(); limiter.enabled = False
res = []
def ok(n, c): res.append(bool(c)); print(('PASS ' if c else 'FAIL ') + n)
def tok(c, url): return re.search(r'name="csrf_token" value="([^"]+)"', c.get(url).get_data(as_text=True)).group(1)
def body(r): return r.get_data(as_text=True)
N = [0]
with app.app_context():
    event.listen(db.engine, 'before_cursor_execute', lambda *a, **k: N.__setitem__(0, N[0] + 1))

with app.app_context():
    co = Company.query.filter_by(slug='pepito').first(); co.plan_name = 'PREMIUM'; co.plan_status = 'ACTIVE'; co.trial_expires_at = None
    base = next(e for e in co.employees if e.schedules and e.services)
    svc = base.services[0]
    for i in range(5):    # 5 profesionales más con el mismo horario
        e = Employee(company=co, name=f'Pro {i}', active=True); e.services = list(base.services); db.session.add(e); db.session.flush()
        for s in base.schedules:
            db.session.add(EmployeeSchedule(employee_id=e.id, weekday=s.weekday, start_time=s.start_time, end_time=s.end_time))
    custs = [Customer(company=co, full_name=f'Cliente {i:03d}', email=f'c{i}@x.com', phone=f'11{i:04d}', password_hash='x') for i in range(60)]
    db.session.add_all(custs); db.session.flush()
    emps = list(co.employees); t = today_ar()
    for k in range(300):
        d = t + timedelta(days=(k % 40) - 10); e = emps[k % len(emps)]
        st = datetime.combine(d, time(9 + (k % 8), 0))
        if Appointment.query.filter_by(employee_id=e.id, start_dt=st).first(): continue
        db.session.add(Appointment(company=co, service=svc, employee=e, customer=custs[k % 60], start_dt=st,
                                   end_dt=st + timedelta(minutes=svc.duration_min), status='BOOKED', manage_token=f'esc{k}'))
    db.session.add(BlockedPeriod(company=co, employee=emps[0], title='x', block_type='manual',
                                 start_dt=datetime.combine(t + timedelta(days=3), time(10)), end_dt=datetime.combine(t + timedelta(days=3), time(12))))
    other = Company(name='Otro Negocio', slug='otro-negocio', plan_name='BASE', plan_status='ACTIVE'); db.session.add(other); db.session.flush()
    db.session.add(Customer(company_id=other.id, full_name='Cliente Ajeno', email='ajeno@x.com', password_hash='x'))
    db.session.commit()
    CID, SID, EIDS = co.id, svc.id, [e.id for e in emps]

print('— Disponibilidad')
with app.app_context():
    co = db.session.get(Company, CID); svc = db.session.get(Service, SID)
    db.session.expire_all(); N[0] = 0
    month = av.get_month_summary(co, svc, t.year, t.month)
    ok(f'un mes con 7 profesionales en pocas consultas ({N[0]})', N[0] <= 20)
    by_day = {d.isoformat(): bool(av.get_availability_for_day(co, svc, d)) for d in
              (date(t.year, t.month, n) for n in range(1, len(month) + 1))}
    ok('el resumen del mes coincide con calcular día por día', month == by_day)
    days = [t + timedelta(days=i) for i in range(14)]
    rng = av.availability_by_day(co, svc, days, EIDS[0], ignore_past=True)
    ok('availability_by_day coincide con get_availability_for_day',
       all(rng[d] == av.get_availability_for_day(co, svc, d, EIDS[0], ignore_past=True) for d in days))
    d3 = t + timedelta(days=3)
    ok('el bloqueo del profesional saca sus horarios de 10 a 12',
       not any(s['employee_id'] == EIDS[0] and 10 <= s['start'].hour < 12 for s in av.get_availability_for_day(co, svc, d3, ignore_past=True)))
    ok('forzando bloqueos (panel) vuelven a aparecer',
       any(s['employee_id'] == EIDS[0] and s['start'].hour == 10 for s in av.get_availability_for_day(co, svc, d3, EIDS[0], ignore_past=True, ignore_blocks=True))
       or not any(sc.weekday == d3.weekday() for sc in db.session.get(Employee, EIDS[0]).schedules))

pub = app.test_client()
N[0] = 0
r = pub.get(f'/api/pepito/availability/month?service_id={SID}&year={t.year}&month={t.month}')
ok(f'API pública del mes: pocas consultas ({N[0]})', r.status_code == 200 and N[0] <= 25)

print('— Panel del negocio')
a = app.test_client()
a.post('/admin/login', data={'email': 'admin@pepito.com', 'password': 'admin123', 'csrf_token': tok(a, '/admin/login')})
worst = {}
for sec in ['overview', 'agenda', 'customers', 'professionals', 'services', 'blocked', 'company', 'payments', 'settings', 'integrations', 'plan']:
    N[0] = 0; r = a.get(f'/admin/pepito?section={sec}')
    worst[sec] = (r.status_code, N[0])
ok('todas las secciones responden', all(s == 200 for s, _ in worst.values()))
ok(f'cada sección hace menos de 40 consultas {dict((k, v[1]) for k, v in worst.items())}', all(n < 40 for _, n in worst.values()))
N[0] = 0; a.get(f'/admin/pepito/api/slots/month?service_id={SID}&employee_id={EIDS[0]}&year={t.year}&month={t.month}')
ok(f'calendario del alta manual: pocas consultas ({N[0]})', N[0] <= 25)
h = body(a.get('/admin/pepito?section=agenda'))
ok('"Nuevo turno" tiene buscador de clientes (no un desplegable cortado)', 'id="nt-customer-search"' in h and 'data-email="c0@x.com"' not in h)
j = a.get('/admin/pepito/api/customers?q=cliente 05').get_json()
ok('el buscador encuentra clientes por nombre', [c['name'] for c in j] == ['Cliente 050', 'Cliente 051', 'Cliente 052', 'Cliente 053', 'Cliente 054', 'Cliente 055', 'Cliente 056', 'Cliente 057', 'Cliente 058', 'Cliente 059'])
ok('busca por teléfono', any(c['email'] == 'c7@x.com' for c in a.get('/admin/pepito/api/customers?q=110007').get_json()))
ok('devuelve como mucho 20', len(a.get('/admin/pepito/api/customers?q=cliente').get_json()) == 20)
ok('con menos de 2 letras no busca', a.get('/admin/pepito/api/customers?q=c').get_json() == [])
ok('no muestra clientes de otro negocio', a.get('/admin/pepito/api/customers?q=ajeno').get_json() == [])
ok('sin sesión no responde datos', app.test_client().get('/admin/pepito/api/customers?q=cliente').status_code in (302, 401, 403))

print('— Plataforma')
with app.app_context():
    for i in range(60):
        db.session.add(Company(name=f'Neg {i:02d}', slug=f'neg-{i:02d}', plan_name='BASE', plan_status='ACTIVE'))
    u = PlatformUser.query.first(); u.set_password('owner12345'); email = u.email; db.session.commit()
p = app.test_client()
p.post('/platform/login', data={'email': email, 'password': 'owner12345', 'csrf_token': tok(p, '/platform/login')})
N[0] = 0; h = body(p.get('/platform/'))
ok(f'la lista de empresas se pagina de a 50 ({N[0]} consultas)', h.count('class="entity-row plat-row"') == 50 and 'Página 1 de 2' in h and N[0] <= 20)
h2 = body(p.get('/platform/?page=2'))
ok('la página 2 muestra el resto', h2.count('class="entity-row plat-row"') == 12 and 'Página 2 de 2' in h2)

print('— Base de datos')
with app.app_context():
    insp = inspect(db.engine)
    from alembic.script import ScriptDirectory
    from flask_migrate import Migrate
    from app.schema import MIGRATIONS_DIR
    head = ScriptDirectory.from_config(app.extensions['migrate'].migrate.get_config(MIGRATIONS_DIR)).get_current_head()
    ok(f'la base queda marcada con la última migración ({head})', db.session.execute(text('SELECT version_num FROM alembic_version')).scalar() == head)
    names = {i['name'] for t_ in ('appointment', 'customer', 'blocked_period', 'slot_hold') for i in insp.get_indexes(t_)}
    ok('se crearon los índices de rendimiento', {'ix_appointment_company_start', 'ix_appointment_employee_start',
                                                 'ix_customer_company_name', 'ix_blocked_period_company_start'} <= names)

print('RESULTADO', 'TODO OK' if all(res) else f'{res.count(False)} FALLAS')
