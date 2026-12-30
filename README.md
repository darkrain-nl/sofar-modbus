# sofar-modbus

Read and configure Sofar Solar inverters over Modbus, as typed Python objects
rather than register numbers.

The library maps Sofar's register set onto
[modbus-connection](https://github.com/home-assistant-libs/modbus-connection)'s
device model: you hand it a `ModbusUnit`, call `async_update()`, and read
sub-systems as attributes. It owns no connection and no I/O policy: the caller
does.

## Supported devices

**`SofarInverter`** covers the current generation: HYD hybrids and KTL-X /
KTLM PV inverters, over the 0x0400 (state and identity), 0x0480 (grid), 0x0500
(off-grid), 0x0580 (PV), 0x0600 (battery), 0x0680 (energy), 0x1000 and 0x1100
(settings), 0x1480 (fault log) and 0x9000 (BTS battery tower) blocks. Serial
prefixes: `SP1`, `SP2`, `ZP1`, `ZP2`, `SM2E`, `ZM2E`, `SH3E`, `SS2E`, `ZS2E`,
`SQ1ES1`, `SA1`, `SB1`, `SC1`, `SD1`, `SF4`, `SH1`, `SL1`, `SJ2`, `SS1`,
including the Azzurro and ZCS rebadges.

**`SofarLegacyInverter`** reads the older generation's PV inverters, the
1-40kW G1 range (KTL-X, TL-G3 and their kin), over the one holding block from
0x0000, with the serial number and firmware versions in an identity record at
input 0x2000-0x200F. It is read-only, and a poll is a single request. Serial
characters 2-3 name the family, after a brand letter (`S`, or `Z` and `T` for
OEM builds): `A1`, `A3`, `B1`, `H1`, `K1` (single phase), `C1`-`C4`, `D1`,
`D3`, `D4`, `F1`-`F4`, `G1`, `G3`, `G4`, `I1`, `J1`, `J2`, `L1`, `N1` (three
phase). The `I` and `J` families have a third MPPT, which the G1 map has no
register for, so only PV1 and PV2 are read. The map follows Sofar's
"1-40kW-G1" protocol v1.01 and is pinned against an SF4 KTL-X and an SA3
TL-G3. This generation's storage and hybrid inverters (families `E1` and `M1`,
the 0x0200 block) are not supported.

```python
inverter = await SofarLegacyInverter.async_detect(connection.for_unit(1))
report = await inverter.async_update()
print(inverter.serial_number, inverter.pv.active_power, "kW")
```

It holds a 50 ms gap before and after each of its requests, from detection
on. A G1 inverter misses a request that follows another device's reply too
closely, and a poll of one request gives a tuner nothing to learn from. A
detection that fails clears the gap again.

A poll that gets no usable answer right after an answered one, whether the
reply is lost, garbled or refused, is retried once while the link stays up,
since one bad exchange would otherwise take every reading down. A poll that
follows an unanswered one is not retried, so an inverter that has gone to
sleep costs one extra timeout and no more.

### Telling the generations apart

The two generations share serial prefixes, and an older inverter times out on
the newer map rather than refusing it, so neither class guesses. Try
`SofarInverter.async_detect()` first, and `SofarLegacyInverter.async_detect()`
when it raises `InverterSilentError`.

### What a model serves

What an inverter serves depends on its model: single or three phase, PV-only
or hybrid, how many MPPT trackers, and whether off-grid (EPS) and
parallel-system registers exist. `async_detect()` reads the serial number and
settles this into an `InverterType` bitmask. Each component declares the mask
it applies to, and a poll reads only the matching ones: an inverter without
batteries never sees a battery register. A caller that already knows the
serial number passes it to the constructor instead, which reads nothing.

A serial matching none of the prefixes above takes its type from the
inverter's own [address masks](#address-masks), during `async_detect()` or,
for a device built from its serial, during setup: the phase count from the
grid block, PV or hybrid from the battery block, the MPPT tier from the
highest PV string served, and a BTS tower from the tower's mask. This follows
Sofar's register map and is not checked against every model, so the model
name stays `None`. An inverter publishing no usable mask keeps the empty type
and polls nothing, and `unrecognized` turns true to say so. A mask read that
times out leaves it false, so a sleeping inverter is never called
unrecognized. `async_detect_type(unit)` asks the same question without a
device, for a caller vetting a serial before setup.

## Usage

```python
import asyncio

from modbus_connection import ModbusSerialParams
from modbus_connection.tmodbus import ModbusConnection
from sofar_modbus import SofarInverter


async def main() -> None:
    connection = ModbusConnection(
        ModbusSerialParams(device="socket://192.168.1.50:8899")
    )
    try:
        inverter = await SofarInverter.async_detect(connection.for_unit(1))
        await inverter.async_update()

        print("Model:", inverter.model, inverter.serial_number)
        print("State:", inverter.state.system_state)
        print("Grid power:", inverter.grid.active_power_output_total, "kW")
        print("PV power:", inverter.pv_1_2.pv_power_total, "kW")
        print("Battery SOC:", inverter.battery_totals.battery_capacity_total, "%")
        print("Solar today:", inverter.energy.solar_generation_today, "kWh")
    finally:
        await connection.close()


asyncio.run(main())
```

A poll reads each sub-system independently: one slow or refused block does
not take the rest of the poll with it. Every update method returns an
`UpdateReport`. A failed component keeps its previous values, does not notify
its listeners, and is listed by attribute name with its error, while every
other component refreshes and notifies once the whole poll is done. A dead
link (`ModbusConnectionError`) raises, and so does a timeout before any
component has answered: an inverter that is not responding is not walked
block by block, paying a timeout for each.

`SofarInverter` reads a failed component once more within the same poll, as
long as another one answered, so a single dropped frame does not cost a value.
Its report lists only what failed both times, and listeners fire once both
attempts are in:

```python
report = await inverter.async_update()
for name, error in report.failed.items():
    print(f"{name} kept its previous values: {error}")
```

## Polling

### Measurements and settings refresh separately

`SofarInverter` splits its poll by what it reads:

- `async_update_readings()`: what the inverter measures, such as power,
  yield, battery, state and faults.
- `async_update_settings()`: what it has been configured to do, registers
  that change when something writes them, not on their own.
- `async_update()`: both, in one merged report, for a caller that does not
  want to schedule them apart.

A report names only what the method it came from polled, and listeners fire
at the end of the poll that read them, so a settings poll does not hold up the
measurements. A settings poll is also how a write is read back: run one after
writing a register to see what took effect.

```python
await inverter.async_update_readings()  # every cycle
await inverter.async_update_settings()  # rarely, and after a write
```

This is worth scheduling: a three-phase HYD hybrid with parallel-system
registers polls 326 registers in 32 blocks, of which the settings are 45
registers in 11 blocks. A single-phase KTL-M splits 185 registers in 13 blocks
into 179 read and 6 configured.

`readings_components` and `settings_components` stay empty until the first
poll settles what the inverter serves, which needs it to answer. A caller
that has to lay out entities before then, say at night, can use
`expected_components`: the components the serial's type implies, as one set,
without touching the link. Once setup settles, it holds what the two plain
properties list, so setup can still add the off-grid components it probed for
and drop the ones a mask denies. An unrecognized serial expects nothing, as
its type comes from the masks.

`identity`, the serial number and firmware versions, is in neither poll: it
never changes, and nothing reads it unasked. `async_read_identity()` reads it,
three tries against a blip, then a warning instead of an error. After that,
each poll that gets an answer tries once more until it reads. An inverter
from `async_detect()` already has it.

### Faults are grouped by subsystem, not by register

The inverter reports faults in 30 registers, `state.fault_1` through
`state.fault_30`, 26 of which have bits assigned. A register is wire format:
`fault_11` holds four shutdown bits and seven fan bits, and battery faults are
spread over nine different registers. Several bits can be set at once, so no
single one of them is "the" fault.

`state.active_faults` decodes the lot into the subsystem each bit belongs to:

```python
from sofar_modbus import FaultCategory

faults = inverter.state.active_faults
for fault in faults:
    print(fault.id, fault.key, fault.category)

if any(fault.category is FaultCategory.BATTERY for fault in faults):
    print("something is wrong with the battery")
```

Each `Fault` carries the vendor's ID, a stable snake_case `key`, and one of
the 17 `FaultCategory` members. `FAULTS` is the full table of the 353 faults
the register map defines, and `FAULTS_BY_ID` indexes it. A register that has
not been read yet contributes nothing, so `active_faults` never reports a
fault the inverter did not actually answer for.

A `SofarLegacyInverter` decodes its own four fault words the same way, into
`pv.active_faults`. The G1 protocol numbers its faults differently (its ID 12
is a GFCI fault, the newer map's is an inverter voltage error), so those come
from a separate table, `sofar_modbus.legacy.LEGACY_FAULTS`. Where a G1 fault
means the same as a newer one it carries the same `key` and category.

The bitmasks only say what is wrong right now, so a fault that clears between
two polls never shows. The inverter also keeps a log of every fault it
raised, and `fault_log.entries` holds its newest ten, newest first:

```python
for entry in inverter.fault_log.entries:
    print(entry.occurred_at, entry.fault.key)
```

`occurred_at` is naive, in the inverter's own clock. Unused slots and IDs not
in `FAULTS` are left out. No address mask covers the log, so setup reads it
once and stops polling it on a model that refuses it, answers junk, or stays
silent through three tries. Once the log has answered, `has_fault_log` turns
true: store it and pass it back as `SofarInverter(..., has_fault_log=True)`,
and setup never drops the log again, whatever the link does that day.

### Numbered strings and corrected totals

PV and battery strings are also reachable by number, as typed views that read
through whichever component polls them:

```python
from sofar_modbus import PV_STRING_COMPONENTS

for number, component in PV_STRING_COMPONENTS.items():
    if component in inverter.readings_components:
        string = inverter.pv_string(number)
        print(number, string.voltage, string.power)
```

`BATTERY_STRING_COMPONENTS` and `battery_string()` do the same for battery
strings. A number outside the mapping raises `ValueError`. A model serving
eight battery strings still answers for the ones with nothing attached, so
`wired_battery_strings` names the served ones that report a voltage.

An energy counter can read back a torn value mid-update. Each one has a
`*_corrected` handle that holds it at its high-water mark through such a read:

```python
total = inverter.energy.solar_generation_total_corrected
total.seed(restored_value)  # before the first poll, e.g. from a saved state
await inverter.async_update_readings()
print(total.value)
```

A seed only ever raises the mark, so a stale saved state seeded late cannot
undo what a poll already read.

## Writing settings

Each setting has a typed write method, which also covers the registers the
device insists on receiving as a block. A component's `write()` still reaches
any writable field by name.

```python
from sofar_modbus import ChargerUseMode, FeedInLimitationMode

await inverter.charger.async_write_mode(ChargerUseMode.PASSIVE_MODE)
await inverter.feed_in.async_write_limit(FeedInLimitationMode.DISABLED, 3000)
await inverter.passive.async_write_power(
    grid_power=-2000, battery_min=0, battery_max=5000
)
await inverter.active_power_control.async_write_active_power_limit(True, 70)
```

`active_power_control` is a live throttle on the inverter's own output,
distinct from `feed_in`, which caps power exported to the grid. It applies to
PV-only inverters as well as hybrids, and takes effect within seconds.

Two commands write a register without a setting behind it: `async_set_time()`
sets the inverter's clock, and `async_start_iv_curve_scan()` sweeps the PV
strings. `supports_set_time` and `supports_iv_curve_scan` say whether this
model takes them: the clock on PV and hybrid inverters, the scan on hybrids.

### Battery cut-offs

The battery cut-offs are written in the SofarCloud app's percentages:

```python
await inverter.async_write_battery_cutoffs(
    on_grid_discharge_cutoff_soc=30,
    off_grid_discharge_cutoff_soc=10,
    off_grid_recovery_soc=15,
    charge_cutoff_soc=95,  # optional; only where the mask declares 0x105B
)
```

It reads the battery configuration fresh, writes it back with only those
values changed, and reads it again to prove the commit: the status register
can report success for an older write. A commit the inverter refuses, or does
not keep, raises `BatteryConfigWriteError`, a `ModbusError` carrying the
reported `BatteryConfigWriteStatus`. Values out of range raise `ValueError`
before anything is written. Each commit is a stored write, so values already
set are not written again, and the call is not meant for automations that run
often. Three-phase hybrids only, and a lead-acid battery is refused: both need
a write no owner has tested yet.

### Self-use extras

SofarCloud keeps the self-use extras (grid charging, battery priority and its
cut-off) as an undocumented time-of-use rule, number 8, at reserved registers:

```python
await inverter.self_use.async_write_settings(
    battery_priority=True, battery_priority_cutoff_soc=70
)
```

The time-of-use registers show one rule at a time, whichever was selected
last, and SofarCloud selects another whenever it reads its Time-of-Use page.
So `grid_charging`, `battery_priority` and `battery_priority_cutoff_soc` read
`None` while another rule shows. A write selects rule 8 first, which saves
nothing, then saves rule 8 with only the given values changed and reads it
back: a save the inverter refuses or does not keep raises `SelfUseWriteError`,
a `ModbusError`. Each save is a stored write, so values already set are not
written again. Hybrids only, and only where the mask declares 0x112B.

## BTS battery towers

A BTS battery tower multiplexes every pack onto one register block, so packs
are read one at a time, by their own call rather than by either poll:

```python
report = await inverter.async_update_packs()
for (group_nr, pack_nr), pack in inverter.battery_packs.items():
    if pack.answered:
        print(group_nr, pack_nr, pack.pack_serial_number, pack.pack_soc)
```

The serial prefix only says a model can take a tower: an `SH1` running a CAN
battery still carries it. So setup reads the tower's layout once, and
`has_battery_tower` reports whether it answered. A refusal means no tower, and
so does a layout of no packs, which another battery's BMS can answer. Silence
means no tower too, unless the caller stored an earlier verdict and passed it
back as `SofarInverter(..., has_battery_tower=True)`; then the layout is read
on the first `async_update_packs()` instead. `expected_components` names
`BATTERY_PACKS` while a tower is settled, and neither `READING_COMPONENTS` nor
`SETTING_COMPONENTS` does.

`battery_tower` holds that layout: `model`, `bms_version`, and 0x900D, whose
high byte, `parallel_group_count`, is how many groups run in parallel, and
whose low byte, `packs_per_group`, how many packs each group holds.
`battery_packs` has one `BatteryPack` per place in it, keyed by
`(group_nr, pack_nr)` from 0: a tower of three groups of one pack reports
0x0301 and serves `(0, 0)`, `(1, 0)` and `(2, 0)`. Once a pack answers,
`packs_in_group` confirms the count from its own registers, and
`cells_in_pack` says how many cells it has.

Each `async_update_packs()` first reads which groups are online (0x9022, one
bit per group), and selects only those, starting at the pack the tower last
served so that one needs no write. A pack whose read fails, whose selection
the tower ignores, or whose group is offline has `answered` false. The report
names `BATTERY_PACKS` as updated when any pack answered, and as failed
otherwise. A dropped link raises.

Selecting a pack writes the selection register (0x9020), and the tower
switches a moment later, so a read waits up to about three seconds for
`pack_id` to name the pack. Asking for the pack a tower already serves writes
nothing, so a tower that rejects the register still reports its current pack.
`async_read_pack()` reads one pack into the shared `battery_pack` instead; it
reads a tower that never switched anyway, so check `answered`.

## A silent inverter

Sofar inverters sleep at night while their adapter stays up. A poll or
`async_detect()` that times out before anything answers, with the link still
open, raises `InverterSilentError`, a `ModbusTimeoutError`. A closed link
raises the plain `ModbusTimeoutError`: then the adapter is gone too.

A link may lose a few replies, so a poll gives up only after four components
in a row time out. Once an inverter is silent, each poll costs one timeout
until it answers again.

A gateway answers for a silent inverter with a target failure for every
component, and the poll raises `InverterSilentError` for that too:

```python
try:
    await inverter.async_update_readings()
except InverterSilentError:
    ...  # asleep, not broken
```

`async_detect()` keeps a gateway's target failure as `GatewayTargetError`.

`async_update_packs()` raises `BatteryTowerSilentError` when the BTS tower
answers with silence on an open link. Both errors derive from `SilentError`,
so one `except SilentError` catches either.

## Diagnostics

`async_read_raw()` dumps every register the inverter reads undecoded, keyed by
address space and address: every block a poll covers, for the sub-systems
this model serves. It fires no update listeners, since a download is not a
poll, though the fields it reads do refresh. The pack block is not in it: a
dump of it would be whichever pack happened to be selected, with nothing to
say which. `redact_serial=True` leaves the serial number's registers out, for
a dump that will be posted publicly. `SofarLegacyInverter` has the same
method.

### Address masks

`async_read_masks()` is the other half of an issue report. Every 64-address
block of the register map opens with a four-register mask naming which of its
registers the model actually serves, and this returns one per block, keyed by
the block's base address; bit *n* of a mask is `base + n`. The mask is the
only dependable statement of what a model supports, because an inverter
answers a register it does not serve rather than refusing it, usually with
zeros but not always. Blocks answering no mask are left out, and the battery
tower's blocks are only asked for once setup has found a tower, since asking
without one buys a timeout. The meter counters are dropped when the energy
block's mask denies them, and an unrecognized serial takes its type from the
masks.

### Checking a real inverter

`script/query.py` reads one inverter once and prints every value it serves,
which is the quickest way to see whether an inverter is reachable, addressed
correctly, and detected as the model you expect:

```bash
# a gateway answering Modbus TCP: pass no framing (502 is the default)
uv run script/query.py 192.168.1.50 --port 502 --unit 1
# a box forwarding the RTU frames over TCP
uv run script/query.py socket://192.168.1.50:8899 --transport serial --unit 1
# a USB or serial adapter
uv run script/query.py /dev/ttyUSB0 --transport serial --unit 1
# an older-generation inverter: its serial and raw blocks, for an issue
uv run script/query.py 192.168.1.50 --legacy
# every register read, plus ranges the library does not model
uv run script/query.py 192.168.1.50 --raw --registers 0x0800:12 --registers 0x2004
# a hybrid with a BTS tower, every pack included, with the reasons
uv run script/query.py 192.168.1.50 --packs --debug
# six pack polls 30 s apart, to see whether a failure repeats
uv run script/query.py 192.168.1.50 --packs --pack-polls 6 --pack-interval 30
```

Which line fits depends on what sits between you and the inverter's RS-485
line, as [Naming the link](#naming-the-link) explains. With a gateway
answering Modbus TCP, leave the framing out: `--framer rtu` there times out on
every register, which looks exactly like an inverter asleep.

The script prints the read count, so a poll's request budget is visible
against real hardware rather than only in the tests, then how long those reads
took (median, p95 and slowest), which is what to judge a timeout against.

It also prints the address masks and the type they declare on their own, next
to the type from the serial. A mismatch there, such as the masks declaring a
PV string the serial's profile lacks, is the first thing to look for when
entities are missing. The lines after it are the library's own verdicts
(unrecognized, battery tower, wired battery strings, clock and IV-curve
support), which decide what Home Assistant creates.

The options:

- `--raw` adds every register it read, undecoded, which is the most helpful
  thing to include in an issue about a wrong value.
- `--registers ADDR[:COUNT]` reads any holding range raw, up to 125 registers
  per range, for checking a register the library does not model yet.
- `--pm` also reads the parallel-system registers.
- `--legacy` skips all of the above for an older-generation inverter: it
  prints the serial number from input register 0x2002 and the raw 0x0000,
  0x0200 and 0x0250 blocks, plus any `--registers` ranges.
- `--packs` runs the pack poll twice, the way Home Assistant does every five
  minutes, and prints each poll's outcome, reads and time, then the tower's
  layout and every pack. The second poll starts at the pack the first left
  selected. `--pack-polls` and `--pack-interval` change how many polls run and
  how far apart.
- `--debug` prints the library's log, which says why setup found a tower or
  not and why a pack did not answer, and every Modbus frame.

The extra reads come after the poll, so they do not count towards its
timings. Selecting a pack writes the tower's selection register (0x9020), so
`--packs` is the one option that writes; without it the script only reads.

## Naming the link

An inverter answers RTU on its RS-485 line, so how to name the link depends on
what sits between you and that line, not on the inverter:

| Between you and the line | Parameters |
| :--- | :--- |
| Nothing: a USB or serial adapter | `ModbusSerialParams(device="/dev/ttyUSB0")` |
| A box forwarding the RTU frames | `ModbusSerialParams(device="socket://host:port")` |
| A gateway answering Modbus TCP | `ModbusTcpParams(host=...)` |

The second one is what `ModbusTcpParams(framer="rtu")` used to spell, which
modbus-connection 4.12 deprecates: those frames are a serial line however they
reach you, and a consumer pooling connections by endpoint opened two links
onto one half-duplex bus when two callers spelled it differently.

ASCII framing is unsupported either way. This library never accepts or
forwards it, and it exposes no connect helper that could, since the caller
builds the `ModbusUnit` and hands it over. An ASCII-framed link is untested
here and nothing works around it.

## How long a request waits

The timeout is spent per request, not per poll, so it is what a poll loses on
every register block that goes unanswered. Setup spends it deliberately:
probing for off-grid registers, or for a battery tower that is not there,
means waiting one out. An inverter itself is quick, and a 48-register block
came back in a median 243 ms on a 4.4 KTLX-G3 over TCP, but what sits between
it and you varies far more than the inverter does, so `SofarInverter` does not
guess a value. The connection's own default, 10 seconds, applies.

Measure before choosing one. `SofarInverter` times every request it makes,
and `inverter.link_stats` holds the latency and failures of the last 200 of
them; `inverter.connected` says whether the link is open. `query.py` takes its
numbers from `sofar_modbus.tuning.TimedUnit`, which wraps a `ModbusUnit` to
the same effect: hand the wrapper to the inverter instead of the unit and read
its `stats`.

A caller who has measured their link states it with `timeout=` on the
constructor or on `async_detect()`, which asks for it through
`ModbusUnit.require_timeout()`. Two things to know before setting one: the
connection runs with the largest value any of its units asks for, so a device
sharing the link can raise it, and a lowered value takes effect at the next
connect rather than on the link already open.

## Tuning the link from its own traffic

`SofarInverter` paces its link from what its own polls tell it, with nothing
for the caller to do. A poll that gives up and raises, because the link is
down or nothing answered, still counts towards the pause after connecting.

It tunes two things. The timeout is not one of them: the connection runs with
the largest timeout any of its units asks for, and a unit that asks for
nothing does not count, so a lower one would also hold every device sharing
the link to it.

**The gap between frames.** A device that cannot take requests back to back
says so by answering the wrong exchange (`ModbusDesyncError`), by reporting
itself busy, or by going quiet on a component that was answering a moment
ago. A desync widens the gap at once, the other two after three polls, from
20 to 30 to 50 ms. Twenty quiet polls give a step back, and each widening
doubles the patience before that is tried again. At 50 ms a poll of forty
reads takes two seconds longer. Registers a model has never served are
exempt, since chasing an absent block would widen the gap forever.

**The pause after the link opens.** Some devices are not ready to answer the
moment the socket is. An opening request counts against the link only when it
goes unanswered and the very next request on the same link is answered within
half the time the opening one waited. A sleeping inverter, a waking one that
answers just past the timeout, a link that cannot open, or an exception reply
teaches nothing. Two such opens earn a quarter second, then half, then one,
then two. Ten opens answered at once give a step back.

`inverter.link_tuning` is what it asks of the link, which is worth putting in
a diagnostics download.

The gap holds before and after each of this inverter's requests, so a device
sharing the connection waits for it too. Requests between two other devices
keep their own pace, and a separate connection to the same line is not held
back at all.

## Debug logging

The `sofar_modbus` logger says, at `DEBUG`, why a device is polled the way it
is and what the tuner changed:

- which model a serial identified as, the type an unrecognized one declared in
  its masks, whether the off-grid block answered, which components a mask
  denied, and the final poll list
- every change the tuner makes to the gap between frames or the pause after
  connecting, and each step it wanted to take but was already at its limit for
- a battery pack starting or stopping to answer, including a tower still
  serving another pack; a pack that keeps answering logs only once

The device lines name the inverter by serial number. The tuner's do not, since
a tuner only holds the unit it tunes.

## Public API

The public API is every name `sofar_modbus` exports in its `__all__`, plus
`sofar_modbus.tuning` for measuring a link. Import from those two and nothing
else: the other submodules, and any name starting with an underscore, are
internal and can move in any release.

From 1.0 on, releases follow [semantic versioning](https://semver.org): a
change that breaks the public API needs a major version.

## Attribution

The register maps are derived from
[homeassistant-solax-modbus](https://github.com/wills106/homeassistant-solax-modbus)
(Apache-2.0), specifically its `plugin_sofar.py`. This library keeps that
project's field keys, scale factors, units and per-model filtering, and is
released under the same license.

Where upstream declares the same key twice, this library keeps both fields and
the docstring on each carries upstream's name. Addresses follow the
manufacturer's protocol spec where the two disagree: PV string 6's power is
read at 0x0595, not aliased onto string 6's current register as upstream has
it.
