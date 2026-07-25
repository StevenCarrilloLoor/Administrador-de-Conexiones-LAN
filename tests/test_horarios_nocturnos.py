"""Horarios que cruzan la medianoche.

Regresion: un horario "sabado de 22:00 a 07:00" dejaba de aplicarse a las 00:00
porque el tramo de madrugada se validaba contra el dia en curso (domingo) en vez
del dia en que empieza la franja (sabado). El equipo recuperaba internet justo a
medianoche, que es exactamente lo que la regla queria evitar.

Calendario usado (2026): lunes 20/7, martes 21/7, sabado 25/7, domingo 26/7.
weekday(): lunes=0 ... domingo=6.
"""
from datetime import datetime

from agent.rule_enforcer import RuleEnforcer, schedule_is_active
from db.repositories import DeviceRepository, RuleRepository

from test_rule_enforcer import FakeCutter, _device

NOCHE_SABADO = {"schedule_start": "22:00", "schedule_end": "07:00", "days_of_week": "5"}


def test_franja_nocturna_cubre_la_madrugada_del_dia_siguiente():
    # Sabado 22:30: dentro de la franja del propio sabado.
    assert schedule_is_active(NOCHE_SABADO, datetime(2026, 7, 25, 22, 30)) is True
    # Domingo 02:00: sigue siendo "la noche del sabado" -> debe seguir bloqueado.
    assert schedule_is_active(NOCHE_SABADO, datetime(2026, 7, 26, 2, 0)) is True
    # Domingo 06:59 justo antes del fin, y 07:00 exacto ya fuera.
    assert schedule_is_active(NOCHE_SABADO, datetime(2026, 7, 26, 6, 59)) is True
    assert schedule_is_active(NOCHE_SABADO, datetime(2026, 7, 26, 7, 0)) is False


def test_franja_nocturna_no_se_aplica_en_la_madrugada_del_propio_dia():
    # Sabado 02:00 pertenece a la noche del VIERNES, que no fue seleccionado.
    assert schedule_is_active(NOCHE_SABADO, datetime(2026, 7, 25, 2, 0)) is False
    # Sabado 21:59, un minuto antes de empezar.
    assert schedule_is_active(NOCHE_SABADO, datetime(2026, 7, 25, 21, 59)) is False
    # Domingo 23:00 seria la noche del domingo, tampoco seleccionada.
    assert schedule_is_active(NOCHE_SABADO, datetime(2026, 7, 26, 23, 0)) is False


def test_franja_diurna_solo_afecta_al_dia_elegido():
    regla = {"schedule_start": "09:00", "schedule_end": "18:00", "days_of_week": "0"}
    assert schedule_is_active(regla, datetime(2026, 7, 20, 12, 0)) is True   # lunes
    assert schedule_is_active(regla, datetime(2026, 7, 20, 18, 0)) is False  # fin exacto
    assert schedule_is_active(regla, datetime(2026, 7, 21, 12, 0)) is False  # martes


def test_franja_sin_dias_aplica_todos_los_dias():
    regla = {"schedule_start": "22:00", "schedule_end": "07:00"}
    assert schedule_is_active(regla, datetime(2026, 7, 25, 23, 0)) is True
    assert schedule_is_active(regla, datetime(2026, 7, 26, 3, 0)) is True
    assert schedule_is_active(regla, datetime(2026, 7, 26, 12, 0)) is False


def test_franja_de_24_horas_y_entradas_invalidas():
    completa = {"schedule_start": "00:00", "schedule_end": "00:00", "days_of_week": "2"}
    assert schedule_is_active(completa, datetime(2026, 7, 22, 3, 0)) is True    # miercoles
    assert schedule_is_active(completa, datetime(2026, 7, 23, 3, 0)) is False   # jueves

    assert schedule_is_active({"schedule_start": "22:00"}, datetime(2026, 7, 25, 23, 0)) is False
    assert schedule_is_active(
        {"schedule_start": "22:00", "schedule_end": "07:00", "days_of_week": "x"},
        datetime(2026, 7, 25, 23, 0),
    ) is False


def test_el_bloqueo_real_no_se_libera_a_medianoche(db):
    """Comprobacion de punta a punta sobre el reconciliador, no solo la funcion."""
    devices, rules, cutter = DeviceRepository(db), RuleRepository(db), FakeCutter()
    device_id = _device(devices, "AA:BB:CC:00:00:0A", "192.168.1.60")
    rules.add("schedule", device_id=device_id, schedule_start="22:00",
              schedule_end="07:00", days_of_week="5")   # sabado
    service = RuleEnforcer(db, cutter=cutter)

    assert service.reconcile(datetime(2026, 7, 25, 23, 30))["status"] == "applied"
    # Cruce de medianoche: antes de la correccion aqui pasaba a "inactive".
    resultado = service.reconcile(datetime(2026, 7, 26, 0, 30))
    assert resultado["status"] == "applied"
    assert resultado["active_device_ids"] == [device_id]
    assert devices.get(device_id)["is_blocked"] == 1

    # A las 07:00 termina la franja y la conexion se restaura.
    fin = service.reconcile(datetime(2026, 7, 26, 7, 0))
    assert fin["status"] == "inactive"
    assert cutter.active_targets() == {}
    assert devices.get(device_id)["is_blocked"] == 0
