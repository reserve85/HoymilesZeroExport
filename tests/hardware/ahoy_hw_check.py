"""Hardware check of the AhoyDTU connection against a real DTU.

Runs the AhoyDTU class of HoymilesZeroExport.py (not a copy) against a real
Ahoy device: reads all values the script uses and, with --write, sets a limit,
turns the inverter off and on again and restores the previous limit.

    python tests/hardware/ahoy_hw_check.py 192.168.10.57
    python tests/hardware/ahoy_hw_check.py 192.168.10.57 --max-power 1500 --password secret --write

The inverter must be producing (daylight) for the --write part.

With --tasmota-ip the grid meter is sampled in the background (about every
0.5 s) to see when a limit change really reaches the grid:

    python tests/hardware/ahoy_hw_check.py 192.168.10.57 --max-power 1500 --write --tasmota-ip 192.168.10.50
"""
import argparse
import csv
import json
import sys
import threading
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


class MeterSampler(threading.Thread):
    """Samples the grid power of a Tasmota meter in the background."""

    def __init__(self, meter, interval):
        super().__init__(daemon=True)
        self.meter = meter
        self.interval = interval
        self.samples = []  # (time, watt)
        self.running = True

    def run(self):
        while self.running:
            start = time.time()
            try:
                self.samples.append((time.time(), self.meter.GetPowermeterWatts()))
            except Exception as e:
                print('meter read failed:', repr(e), flush=True)
            time.sleep(max(0.0, self.interval - (time.time() - start)))

    def value_before(self, t):
        before = [w for ts, w in self.samples if t - 3 <= ts <= t]
        return sorted(before)[len(before) // 2] if before else None

    def reaction(self, t0, t_end, expected_delta):
        """Seconds from t0 until the grid moved by half of expected_delta (grid gets + when the inverter delivers less)."""
        base = self.value_before(t0)
        if base is None or abs(expected_delta) < 20:
            return None, base, None
        for ts, w in self.samples:
            if t0 < ts <= t_end and (w - base) * expected_delta > 0 and abs(w - base) >= abs(expected_delta) / 2:
                return ts - t0, base, w
        return None, base, None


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
    parser.add_argument('--tasmota-ip', default=None, help='grid meter (Tasmota) to see the real reaction at the grid')
    parser.add_argument('--tasmota-user', default='')
    parser.add_argument('--tasmota-password', default='')
    parser.add_argument('--tasmota-status', default='StatusSNS')
    parser.add_argument('--tasmota-prefix', default='SML')
    parser.add_argument('--tasmota-label', default='curr_w')
    parser.add_argument('--tasmota-input-label', default='', help='with --tasmota-output-label: power = input - output')
    parser.add_argument('--tasmota-output-label', default='')
    parser.add_argument('--meter-interval', type=float, default=0.5)
    parser.add_argument('--csv', default='ahoy_hw_check_meter.csv', help='meter samples are written here')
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

    sampler = None
    if args.tasmota_ip:
        calculate = bool(args.tasmota_input_label and args.tasmota_output_label)
        meter = hze.Tasmota(args.tasmota_ip, args.tasmota_user, args.tasmota_password, args.tasmota_status,
                            args.tasmota_prefix, args.tasmota_label, args.tasmota_input_label,
                            args.tasmota_output_label, calculate)
        check('tasmota meter readable', True, f'= {meter.GetPowermeterWatts()} W')
        sampler = MeterSampler(meter, args.meter_interval)
        sampler.start()
    events = []  # (name, t0, ac_before, ac_after)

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
            ac0 = dtu.GetACPower(i)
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
            events.append(('reduce', t0, ac0, value))

            # 2. power off
            t0 = time.time()
            ac0 = dtu.GetACPower(i)
            dtu.SetPowerStatus(i, False)
            check(f'#{i} SetPowerStatus off accepted', True)
            ok, value, t = wait_for('power state standby', lambda: (state() == 5, state()), 60, 0.5)
            timings.append(('off: PowerState Standby', time.time() - t0))
            check(f'#{i} PowerState = 5 (Standby)', ok, f'= {value} after {timings[-1][1]:.1f} s')
            check(f'#{i} still available while off', dtu.GetAvailable(i))
            ok, value, t = wait_for('ac power 0', lambda: (dtu.GetACPower(i) <= 2, dtu.GetACPower(i)), 120, 1)
            timings.append(('off: AC power 0 W', time.time() - t0))
            check(f'#{i} AC power ~0 W while off', ok, f'= {value} W after {timings[-1][1]:.1f} s')
            time.sleep(5)
            events.append(('off', t0, ac0, dtu.GetACPower(i)))

            # 3. power on (limit is still the test limit)
            t0 = time.time()
            ac0 = dtu.GetACPower(i)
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
            events.append(('on', t0, ac0, dtu.GetACPower(i)))

            # 4. increase back to the original limit
            restore = int(round(original_limit)) if original_limit >= 1 else max_power[i]
            t0 = time.time()
            ac0 = dtu.GetACPower(i)
            dtu.SetLimit(i, restore)
            ack = dtu.WaitForAck(i, 20)
            timings.append(('increase: ack', time.time() - t0))
            check(f'#{i} increase: WaitForAck', ack, f'after {timings[-1][1]:.1f} s')
            target = min(baseline, restore) * 0.85
            ok, value, t = wait_for('ac power back up', lambda: (dtu.GetACPower(i) >= target, dtu.GetACPower(i)), 180, 1)
            timings.append((f'increase: AC power >= {target:.0f} W (85 % of start)', time.time() - t0))
            check(f'#{i} increase: AC power back up', ok, f'= {value} W after {timings[-1][1]:.1f} s (sun may have changed)')

            time.sleep(5)
            events.append(('increase', t0, ac0, dtu.GetACPower(i)))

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

    if sampler:
        sampler.running = False
        sampler.join(5)
        print('\ngrid meter (Tasmota) reaction, time until the grid moved by half of the AC change seen by Ahoy:')
        for k, (name, t0, ac_before, ac_after) in enumerate(events):
            t_end = events[k + 1][1] if k + 1 < len(events) else time.time()
            seconds, base, w = sampler.reaction(t0, t_end, ac_before - ac_after)
            if seconds is None:
                print(f'  {name:<10} AC {ac_before} -> {ac_after} W, grid before {base} W: no clear reaction (change too small or masked by load)')
            else:
                print(f'  {name:<10} AC {ac_before} -> {ac_after} W, grid {base} -> {w} W after {seconds:5.1f} s')
            check(f'meter sees {name}', seconds is not None or abs(ac_before - ac_after) < 20)
        with open(args.csv, 'w', newline='') as f:
            writer = csv.writer(f, delimiter=';')
            writer.writerow(['time', 'seconds', 'grid_w', 'event'])
            start = sampler.samples[0][0] if sampler.samples else 0
            rows = [(ts, w, '') for ts, w in sampler.samples] + [(t0, '', name) for name, t0, _, _ in events]
            for ts, w, name in sorted(rows, key=lambda row: row[0]):
                writer.writerow([time.strftime('%H:%M:%S', time.localtime(ts)) + f'.{int(ts % 1 * 10)}', f'{ts - start:.1f}', w, name])
        print(f'meter samples written to {args.csv} ({len(sampler.samples)} samples)')

    failed = [r for r in RESULTS if not r[1]]
    print(f'\n{len(RESULTS) - len(failed)} OK, {len(failed)} FAIL')
    for name, _, detail in failed:
        print('FAIL:', name, detail)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
