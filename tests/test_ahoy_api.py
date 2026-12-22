"""AhoyDTU REST API: 0.8.x and 0.9.x answers, without a network."""
import pytest

from harness import load_script

# answers of AhoyDTU 0.9.0 (src/web/RestApi.h), reduced to the fields the script reads
AHOY_09 = {
    '/api/system': {'generic': {'version': '0.9.0'}},
    '/api/inverter/id/0': {
        'id': 0,
        'Ac': {'Power': 312.5, 'Voltage': 231.2},
        'Dc1': {'Voltage': 31.2, 'Power': 160.1},
        'Dc2': {'Voltage': 33.4, 'Power': 170.3},
        'Status': {'Temperature': 41.3, 'ActivePowerControl': 50.0, 'PowerState': 2.0},
        'success': False,  # Ahoy 0.9.0 always reports false here
    },
    '/api/inverter/list': {'inverter': [{'id': 0, 'name': 'HM-800', 'serial': '1161abcdef'}]},
    '/api/inverter/pwrack/0': {'ack': True, 'success': False},
}

# answers of AhoyDTU 0.8.x
AHOY_08 = {
    '/api/system': {'version': '0.8.155'},
    '/api/live': {'ch0_fld_names': ['U_AC', 'P_AC', 'Temp'], 'fld_names': ['U_DC', 'I_DC']},
    '/api/inverter/id/0': {
        'ch': [[230, 300, 40], [30.5, 1], [33.4, 1]],
        'power_limit_read': 60, 'power_limit_ack': True, 'serial': '1161abcdef', 'name': 'HM-800',
    },
    '/api/index': {'inverter': [{'is_avail': True}]},
}


def _ahoy(answers):
    hze = load_script(inverters=(800,))
    dtu = hze.AhoyDTU(1, '127.0.0.1', '')
    dtu.GetJson = lambda path: answers[path]
    dtu.posts = []
    dtu.GetResponseJson = lambda path, obj: (dtu.posts.append((path, obj)), {'success': True})[1]
    dtu.CheckMinVersion()
    return hze, dtu


@pytest.mark.parametrize('answers, api_v09, power, limit, temperature, min_voltage', [
    (AHOY_09, True, 312, 400.0, '41.3 degC', 31.2),
    (AHOY_08, False, 300, 480.0, '40 degC', 30.5),
])
def test_read_values(answers, api_v09, power, limit, temperature, min_voltage):
    hze, dtu = _ahoy(answers)
    assert dtu.ApiV09 is api_v09
    assert dtu.GetAvailable(0)
    assert dtu.GetACPower(0) == power
    assert dtu.GetActualLimitInW(0) == limit
    dtu.GetInfo(0)
    assert hze.NAME[0] == 'HM-800'
    assert hze.SERIAL_NUMBER[0] == '1161abcdef'
    assert hze.TEMPERATURE[0] == temperature
    assert dtu.GetPanelMinVoltage(0) == min_voltage
    assert dtu.WaitForAck(0, 2)


def test_v09_available_from_power_state():
    _, dtu = _ahoy(AHOY_09)
    for state, available in ((0, False), (1, True), (2, True), (5, True)):
        AHOY_09['/api/inverter/id/0']['Status']['PowerState'] = state
        assert dtu.GetAvailable(0) is available
    AHOY_09['/api/inverter/id/0']['Status']['PowerState'] = 2.0


def test_v09_panel_voltage_ignores_excluded_panels():
    hze, dtu = _ahoy(AHOY_09)
    hze.HOY_BATTERY_IGNORE_PANELS[0] = '1'
    assert dtu.GetPanelMinVoltage(0) == 33.4


def test_v09_limit_below_1_watt_is_sent_as_1_watt():
    hze, dtu = _ahoy(AHOY_09)
    dtu.SetLimit(0, 0)
    assert dtu.posts == [('/api/ctrl', {'cmd': 'limit_nonpersistent_absolute', 'val': 1, 'id': 0, 'token': ''})]
    assert hze.CURRENT_LIMIT[0] == 0
