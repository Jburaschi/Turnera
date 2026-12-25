"""Reprogramar y reasignar turnos desde la agenda, y anticipación mínima /
máxima para reservar online."""
import re
from datetime import date, datetime, time, timedelta
from app import create_app
from app.extensions import db, limiter
from app.models import *
from app.services import availability as av
from app.services.holidays_ar import holiday_name
from app.blueprints.admin import agenda as agenda_mod
from app.timeutils import today_ar, now_ar
app = create_app(); limiter.enabled = False
res = []
def ok(n, c): res.append(bool(c)); print(('PASS ' if c else 'FAIL ') + n)
def tok(c, url): return re.search(r'name="csrf_token" value="([^"]+)"', c.get(url).get_data(as_text=True)).group(1)
def body(r): return r.get_data(as_text=True)
avisos = []
agenda_mod.send_booking_rescheduled = lambda ap, manage_url: avisos.append((ap.id, ap.employee_id, ap.start_dt))

with app.app_context():
    co = Company.query.filter_by(slug='pepito').first(); co.plan_status = 'ACTIVE'; co.trial_expires_at = None
    emps = [e for e in co.employees if e.active and e.services and e.schedules]
    e1 = emps[0]; e2 = next(e for e in emps[1:] if set(e.services) & set(e1.services))
    svc = next(s for s in e1.services if s in e2.services)
    t = today_ar()
    def free_day(emp, start=3):
        for i in range(start, 40):
            d = t + timedelta(days=i)
            if holiday_name(d): continue
            sl = av.get_availability_for_day(co, svc, d, emp.id, ignore_past=True)
            if len(sl) >= 6: return d, sl
    d1, sl1 = free_day(e1)
    a1 = Appointment(company=co, service=svc, employee=e1, start_dt=sl1[0]['start'], end_dt=sl1[0]['end'],
                     status='BOOKED', guest_name='Ana', guest_email='ana@x.com', manage_token='rp1', reminder_sent=True)
    # otro turno de e1 más tarde ese día, para probar choques
    later = sl1[-1]
    a2 = Appointment(company=co, service=svc, employee=e1, start_dt=later['start'], end_dt=later['end'],
                     status='BOOKED', guest_name='Beto', manage_token='rp2')
    canceled = Appointment(company=co, service=svc, employee=e1, start_dt=sl1[2]['start'], end_dt=sl1[2]['end'],
                           status='CANCELED', guest_name='Caro', manage_token='rp3')
    db.session.add_all([a1, a2, canceled])
    staff = AdminUser(company_id=co.id, email='recepcion@pepito.com', name='Recepción', role='staff', active=True)
    staff.set_password('recepcion123'); db.session.add(staff)
    other = Company(name='Otro', slug='otro-rp', plan_name='BASE', plan_status='ACTIVE'); db.session.add(other); db.session.flush()
    oe = Employee(company_id=other.id, name='X', active=True); db.session.add(oe); db.session.flush()
    os_ = Service(company_id=other.id, name='S', duration_min=30, price=1); db.session.add(os_); db.session.flush()
    foreign = Appointment(company_id=other.id, service_id=os_.id, employee_id=oe.id, start_dt=sl1[0]['start'], end_dt=sl1[0]['end'], status='BOOKED', guest_name='Z', manage_token='rp4')
    db.session.add(foreign); db.session.commit()
    A1, A2, CAN, FOR = a1.id, a2.id, canceled.id, foreign.id
    E1, E2, SID, D1 = e1.id, e2.id, svc.id, d1
    A1_START, A1_END = a1.start_dt, a1.end_dt
    step = timedelta(minutes=av.SLOT_STEP_MIN)

r = app.test_client()
r.post('/admin/login', data={'email': 'recepcion@pepito.com', 'password': 'recepcion123', 'csrf_token': tok(r, '/admin/login')})
A = '/admin/pepito?section=agenda'

print('— Agenda')
h = body(r.get(f'{A}&day={D1.isoformat()}'))
ok('la recepción ve el botón "Reprogramar o cambiar profesional"', 'id="ag2d-move-toggle"' in h and 'Reprogramar o cambiar profesional' in h)
ok('cada turno lleva los datos para reprogramar', f'data-ap-employee-id="{E1}"' in h and f'data-ap-start="{A1_START.isoformat()}"' in h)

print('— Horarios para mover')
base = f'/admin/pepito/api/slots?service_id={SID}&employee_id={E1}&day={D1.isoformat()}'
sin = {s['value'] for s in r.get(base).get_json()}
con = {s['value'] for s in r.get(base + f'&exclude_appointment_id={A1}').get_json()}
ok('sin excluir, el horario del turno no aparece libre', A1_START.isoformat() not in sin)
ok('al mover el turno, su propio horario y los que se superponen aparecen libres', A1_START.isoformat() in con and (A1_START + step).isoformat() in con)
ok('un turno de otro negocio no se puede usar para liberar horarios', {s['value'] for s in r.get(base + f'&exclude_appointment_id={FOR}').get_json()} == sin)

def move(apid, emp, start, **extra):
    data = {'csrf_token': tok(r, A), 'service_id': SID, 'employee_id': emp, 'start_dt': start.isoformat()}
    data.update(extra)
    return r.post(f'/admin/pepito/appointments/{apid}/reschedule', data=data, follow_redirects=True)

print('— Reprogramar')
new_start = A1_START + step
h = body(move(A1, E1, new_start))
with app.app_context():
    ap = db.session.get(Appointment, A1)
    ok('la recepción mueve el turno 15 min más tarde (se superpone con el suyo)', ap.start_dt == new_start and ap.end_dt == A1_END + step and 'Turno reprogramado' in h)
    ok('el recordatorio se vuelve a mandar para el horario nuevo', ap.reminder_sent is False)
    ok('se le avisa al cliente', avisos and avisos[-1][0] == A1)

print('— Cambiar de profesional')
with app.app_context():
    co = db.session.get(Company, Company.query.filter_by(slug='pepito').first().id)
    target = next(s['start'] for s in av.get_availability_for_day(co, db.session.get(Service, SID), D1, E2, ignore_past=True))
move(A1, E2, target)
with app.app_context():
    ap = db.session.get(Appointment, A1)
    ok('el turno pasa al otro profesional', ap.employee_id == E2 and ap.start_dt == target)
    log = AppointmentLog.query.filter_by(appointment_id=A1, action='RESCHEDULED').order_by(AppointmentLog.id.desc()).first()
    ok(f'el historial registra el cambio de profesional ({log.notes})', log and '→' in (log.notes or '') and log.actor_name == 'Recepción')

print('— Lo que no se puede')
with app.app_context():
    a2 = db.session.get(Appointment, A2); a2_start = a2.start_dt
h = body(move(A1, E1, a2_start))
with app.app_context():
    ok('no se puede mover encima de otro turno', db.session.get(Appointment, A1).employee_id == E2 and 'ya no está libre' in h)
h = body(move(CAN, E1, A1_START))
with app.app_context():
    ok('un turno cancelado no se reprograma', db.session.get(Appointment, CAN).status == 'CANCELED' and 'Solo se pueden reprogramar' in h)
ok('un turno de otro negocio da 404', move(FOR, E1, A1_START).status_code == 404)

print('— Bloqueos')
with app.app_context():
    db.session.add(BlockedPeriod(company_id=Company.query.filter_by(slug='pepito').first().id, employee_id=E1, title='Curso', block_type='training',
                                 start_dt=datetime.combine(D1, time.min), end_dt=datetime.combine(D1, time.max)))
    db.session.commit()
move(A1, E1, A1_START)
with app.app_context():
    ok('sobre un día bloqueado no se puede', db.session.get(Appointment, A1).employee_id == E2)
move(A1, E1, A1_START, ignore_blocks='1')
with app.app_context():
    ap = db.session.get(Appointment, A1)
    log = AppointmentLog.query.filter_by(appointment_id=A1, action='RESCHEDULED').order_by(AppointmentLog.id.desc()).first()
    ok('forzando el bloqueo sí, y queda anotado', ap.employee_id == E1 and ap.start_dt == A1_START and 'forzado' in (log.notes or ''))

print('— Anticipación para reservar online')
o = app.test_client()
o.post('/admin/login', data={'email': 'admin@pepito.com', 'password': 'admin123', 'csrf_token': tok(o, '/admin/login')})
S = '/admin/pepito?section=settings'
h = body(o.get(S))
ok('Reglas de reserva tiene los campos nuevos', 'name="min_notice_hours"' in h and 'name="max_days_ahead"' in h)
with app.app_context():
    cfg = Company.query.filter_by(slug='pepito').first().config
    ok('por defecto: sin anticipación y sin límite', cfg.min_notice_minutes == 0 and cfg.max_days_ahead is None)
o.post('/admin/pepito/company', data={'csrf_token': tok(o, S), 'target_section': 'settings', 'min_notice_hours': '48',
                                       'max_days_ahead': '12', 'cancelation_limit_hours': '24'})
with app.app_context():
    co = Company.query.filter_by(slug='pepito').first(); cfg = co.config
    ok('se guardan (48 h = 2880 min, 12 días)', cfg.min_notice_minutes == 2880 and cfg.max_days_ahead == 12)
    svc = db.session.get(Service, SID)
    tomorrow = t + timedelta(days=1)
    ok('online: mañana no ofrece horarios (pide 48 h)', av.get_availability_for_day(co, svc, tomorrow) == [])
    ok('desde el panel mañana sí (no se limita)', bool(av.get_availability_for_day(co, svc, tomorrow, ignore_past=True))
       or not any(sc.weekday == tomorrow.weekday() for e in co.employees for sc in e.schedules) or holiday_name(tomorrow))
    far = t + timedelta(days=13)
    ok('online: después de 12 días no hay horarios', av.get_availability_for_day(co, svc, far) == [])
    month = av.get_month_summary(co, svc, far.year, far.month)
    ok('y el calendario del mes los marca sin lugar', month[far.isoformat()] is False)
    ok('el primer horario ofrecido respeta las 48 h',
       all(s['start'] >= now_ar() + timedelta(hours=48) for d in range(0, 6) for s in av.get_availability_for_day(co, svc, t + timedelta(days=d))))
    mid = next((t + timedelta(days=i) for i in range(3, 12) if av.get_availability_for_day(co, svc, t + timedelta(days=i))), None)
    ok('entre las 48 h y los 12 días se puede reservar', mid is not None)
# la reserva directa (sin pasar por el calendario) también se rechaza
with app.app_context():
    co = Company.query.filter_by(slug='pepito').first()
    soon = av.get_availability_for_day(co, db.session.get(Service, SID), tomorrow, E1, ignore_past=True)
p = app.test_client()
if soon:
    t2 = tok(p, '/pepito/booking')
    p.post('/pepito/book', data={'csrf_token': t2, 'service_id': SID, 'employee_id': E1, 'start_dt': soon[-1]['start'].isoformat(),
                                 'guest_name': 'Apurado', 'guest_phone': '11', 'guest_email': 'ap@x.com'})
    with app.app_context():
        ok('una reserva online dentro de las 48 h se rechaza', Appointment.query.filter_by(guest_name='Apurado').count() == 0)
o.post('/admin/pepito/company', data={'csrf_token': tok(o, S), 'target_section': 'settings', 'min_notice_hours': '0',
                                       'max_days_ahead': '', 'cancelation_limit_hours': '24'})
with app.app_context():
    cfg = Company.query.filter_by(slug='pepito').first().config
    ok('se pueden volver a sacar (0 y vacío)', cfg.min_notice_minutes == 0 and cfg.max_days_ahead is None)

print('RESULTADO', 'TODO OK' if all(res) else f'{res.count(False)} FALLAS')
