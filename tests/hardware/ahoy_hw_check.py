"""Hardware check of the AhoyDTU connection against a real DTU.

Runs the AhoyDTU class of HoymilesZeroExport.py (not a copy) against a real
Ahoy device: reads all values the script uses and, with --write, sets a limit,
turns the inverter off and on again and restores the previous limit.

    python tests/hardware/ahoy_hw_check.py 192.168.10.57
    python tests/hardware/ahoy_hw_check.py 192.168.10.57 --max-power 1500 --password secret --write

The inverter must be producing (daylight) for the --write part.
"""
import argparse
import json
import sys
import time
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from harness import load_script  # noqa: E402

RESULTS = []


def check(name, ok, detail=''):
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'OK ' if ok else 'FAIL'}] {name} {detail}", flush=True)
    return ok


def wait_for(description, condition, timeout, interval=1):
    start = time.time()
    value = None
    while time.time() < start + timeout:
        try:
            value = condition()
            if value[0]:
                return True, value[1], time.time() - start
        except Exception as e:  # keep polling, the DTU can answer slowly
            value = (False, repr(e))
        time.sleep(interval)
    return False, value[1] if value else None, time.time() - start


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('ip')
    parser.add_argument('--password', default='')
    parser.add_argument('--inverter', type=int, default=None, help='inverter id, default: all')
    parser.add_argument('--write', action='store_true', help='also set limit and power off / on')
    parser.add_argument('--max-power', type=int, nargs='*', default=None,
                        help='rated power per inverter in W (Ahoy 0.9 can report max_pwr = 0)')
    parser.add_argument('--test-limit', type=int, default=None,
                        help='test limit in W, default: half of the current AC power, at least 5 %% of max power')
    args = parser.parse_args()

    inverter_list = requests.get(f'http://{args.ip}/api/inverter/list', timeout=10).json()
    inverters = inverter_list['inverter']
    print('inverter list:', json.dumps(inverters, indent=1))
    if args.max_power:
        if len(args.max_power) != len(inverters):
            sys.exit(f'--max-power needs {len(inverters)} values, one per inverter')
        max_power = args.max_power
    else:
        max_power = [int(inv.get('max_pwr') or 0) for inv in inverters]
        if 0 in max_power:
            sys.exit(f'Ahoy reports max_pwr = 0 for an inverter ({max_power}), pass --max-power, e.g. --max-power 1500')

    hze = load_script(inverters=tuple(max_power))
    dtu = hze.AhoyDTU(len(inverters), args.ip, args.password)

    dtu.CheckMinVersion()
    check('version detection', dtu.ApiV09, f'ApiV09={dtu.ApiV09}')

    ids = [args.inverter] if args.inverter is not None else [int(inv['id']) for inv in inverters]
    for i in ids:
        print(f'\n===== inverter {i} =====')
        print('raw /api/inverter/id:', json.dumps(dtu.GetJson(f'/api/inverter/id/{i}')))
        try:
            dtu.GetInfo(i)
            check(f'#{i} GetInfo', hze.NAME[i] != 'yet unknown', f'name={hze.NAME[i]} serial={hze.SERIAL_NUMBER[i]} temp={hze.TEMPERATURE[i]}')
        except Exception as e:
            check(f'#{i} GetInfo', False, repr(e))
        for name, func in (('GetAvailable', dtu.GetAvailable), ('GetACPower', dtu.GetACPower),
                           ('GetActualLimitInW', dtu.GetActualLimitInW), ('GetTemperature', dtu.GetTemperature),
                           ('GetPanelMinVoltage', dtu.GetPanelMinVoltage)):
            try:
                value = func(i)
                check(f'#{i} {name}', True, f'= {value}')
            except Exception as e:
                check(f'#{i} {name}', False, repr(e))

        if not args.write:
            continue
        if not dtu.GetAvailable(i):
            check(f'#{i} write tests', False, 'inverter not available (no daylight?), skipped')
            continue

        original_limit = dtu.GetActualLimitInW(i)
        baseline = dtu.GetACPower(i)
        if args.test_limit:
            test_limit = args.test_limit
        else:
            # below the current output, otherwise the limit does not limit anything
            test_limit = max(int(max_power[i] * 0.05), int(baseline * 0.5))
        print(f'original limit {original_limit:.0f} W, AC power {baseline} W, test limit {test_limit} W')
        if baseline < test_limit * 1.3:
            print('WARNING: AC power is hardly above the test limit, the reduction can not be verified well')
        timings = []
        state = lambda: dtu.GetInverterData(i)['Status'].get('PowerState')
        dtu.Token = ''  # forces the ERR_PROTECTED -> Authenticate path if a password is set
        try:
            # 1. reduce
            t0 = time.time()
            dtu.SetLimit(i, test_limit)
            check(f'#{i} SetLimit {test_limit} W accepted', True, f'token={"yes" if dtu.Token else "not needed"}')
            ack = dtu.WaitForAck(i, 20)
            timings.append(('reduce: ack', time.time() - t0))
            check(f'#{i} WaitForAck', ack, f'after {timings[-1][1]:.1f} s')
            ok, value, t = wait_for('limit read back', lambda: (
                abs(dtu.GetActualLimitInW(i) - test_limit) <= max_power[i] * 0.02, dtu.GetActualLimitInW(i)), 60, 0.5)
            timings.append(('reduce: limit read back', time.time() - t0))
            check(f'#{i} limit read back', ok, f'= {value} W after {timings[-1][1]:.1f} s')
            ok, value, t = wait_for('ac power below limit', lambda: (
                dtu.GetACPower(i) <= test_limit * 1.05 + 5, dtu.GetACPower(i)), 120, 1)
            timings.append((f'reduce: AC power {baseline} W -> <= {test_limit} W', time.time() - t0))
            check(f'#{i} AC power <= limit', ok, f'= {value} W after {timings[-1][1]:.1f} s')
            time.sleep(10)
            value = dtu.GetACPower(i)
            check(f'#{i} AC power stays <= limit (10 s later)', value <= test_limit * 1.05 + 5, f'= {value} W')

            # 2. power off
            t0 = time.time()
            dtu.SetPowerStatus(i, False)
            check(f'#{i} SetPowerStatus off accepted', True)
            ok, value, t = wait_for('power state standby', lambda: (state() == 5, state()), 60, 0.5)
            timings.append(('off: PowerState Standby', time.time() - t0))
            check(f'#{i} PowerState = 5 (Standby)', ok, f'= {value} after {timings[-1][1]:.1f} s')
            check(f'#{i} still available while off', dtu.GetAvailable(i))
            ok, value, t = wait_for('ac power 0', lambda: (dtu.GetACPower(i) <= 2, dtu.GetACPower(i)), 120, 1)
            timings.append(('off: AC power 0 W', time.time() - t0))
            check(f'#{i} AC power ~0 W while off', ok, f'= {value} W after {timings[-1][1]:.1f} s')

            # 3. power on (limit is still the test limit)
            t0 = time.time()
            dtu.SetPowerStatus(i, True)
            check(f'#{i} SetPowerStatus on accepted', True)
            ok, value, t = wait_for('power state on', lambda: (state() not in (0, 5), state()), 120, 0.5)
            timings.append(('on: PowerState on', time.time() - t0))
            check(f'#{i} PowerState back on', ok, f'= {value} after {timings[-1][1]:.1f} s')
            ok, value, t = wait_for('ac power back', lambda: (dtu.GetACPower(i) > 2, dtu.GetACPower(i)), 300, 1)
            timings.append(('on: AC power > 0 W', time.time() - t0))
            check(f'#{i} AC power back after on', ok, f'= {value} W after {timings[-1][1]:.1f} s')
            time.sleep(5)
            print(f'after on: limit read back {dtu.GetActualLimitInW(i)} W, AC power {dtu.GetACPower(i)} W')

            # 4. increase back to the original limit
            restore = int(round(original_limit)) if original_limit >= 1 else max_power[i]
            t0 = time.time()
            dtu.SetLimit(i, restore)
            ack = dtu.WaitForAck(i, 20)
            timings.append(('increase: ack', time.time() - t0))
            check(f'#{i} increase: WaitForAck', ack, f'after {timings[-1][1]:.1f} s')
            target = min(baseline, restore) * 0.85
            ok, value, t = wait_for('ac power back up', lambda: (dtu.GetACPower(i) >= target, dtu.GetACPower(i)), 180, 1)
            timings.append((f'increase: AC power >= {target:.0f} W (85 % of start)', time.time() - t0))
            check(f'#{i} increase: AC power back up', ok, f'= {value} W after {timings[-1][1]:.1f} s (sun may have changed)')

            print('\nreaction times:')
            for name, seconds in timings:
                print(f'  {name:<50} {seconds:6.1f} s')
        except Exception as e:
            check(f'#{i} write tests', False, repr(e))
        finally:
            # restore: power on and the previous limit
            # a limit of 0 means Ahoy has not read it yet: restore 100 %
            restore = int(round(original_limit)) if original_limit >= 1 else max_power[i]
            for attempt in range(3):
                try:
                    dtu.SetPowerStatus(i, True)
                    dtu.SetLimit(i, restore)
                    check(f'#{i} restore limit {restore} W', dtu.WaitForAck(i, 20))
                    break
                except Exception as e:
                    print('restore failed, retry:', repr(e))
                    time.sleep(10)

    failed = [r for r in RESULTS if not r[1]]
    print(f'\n{len(RESULTS) - len(failed)} OK, {len(failed)} FAIL')
    for name, _, detail in failed:
        print('FAIL:', name, detail)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
