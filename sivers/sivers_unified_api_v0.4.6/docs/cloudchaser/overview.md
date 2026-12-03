# Cloudchaser — Stampede and Blueway

Cloudchaser is a beamformer family with two chips:

| Chip | Class | Direction |
|---|---|---|
| Stampede | `Stampede` | TX — signal flows **beam → channels** (one input distributed to many antenna elements) |
| Blueway | `Blueway` | RX — signal flows **channels → beam** (many antenna inputs combined to one output) |

Each chip has 8 **channels** — `h0`–`h3` (horizontal polarisation) and `v0`–`v3` (vertical polarisation) — and 2 **beam ports**, `b0` and `b1`.

This guide covers what is specific to Cloudchaser. For field and register access, batching and debugging, see [getting_started.md](../getting_started.md).

---

## Connecting

Both chips are controlled over SPI. Two SPI interfaces are supported:

| Interface | Platform | How to use it |
|---|---|---|
| USB-SPI adapter (FTDI) | Windows | Default, nothing to set up |
| Raspberry Pi SPI0 | Linux on a Raspberry Pi | Create an `SPI_Raspberry` and pass it as `spi_obj` |

With a USB-SPI adapter:

```python
from sivers_api import Stampede, Blueway

chip = Stampede()            # chip_id 0 on the default adapter
chip.init()

rx = Blueway(chip_id=1)      # a second chip with a different chip_id
rx.init()
```

### Raspberry Pi

Any Raspberry Pi model works, including the Pi 5. Install the package with the `raspberrypi` option and enable SPI as described in [installation.md](../installation.md#raspberry-pi). No other device-tree overlay is needed for one or two chips.

#### Wiring

Connect the board's SPI and control signals to these pins on the Pi's 40-pin header. The layout is the same on every Pi with a 40-pin header, including the Pi 5.

| Signal | Pi GPIO (BCM) | Header pin | |
|---|---|---|---|
| SPI clock (SCLK) | GPIO 11 | 23 | fixed |
| SPI data, Pi → chip (MOSI) | GPIO 10 | 19 | fixed |
| SPI data, chip → Pi (MISO) | GPIO 9 | 21 | fixed |
| Chip select, first chip | GPIO 8 (CE0) | 24 | `csn=0` |
| Chip select, second chip | GPIO 7 (CE1) | 26 | `csn=1` |
| Reset | GPIO 6 | 31 | default, change with `reset=` |
| Beam update | GPIO 13 | 33 | default, change with `beam_up=` |
| Ground | — | 25, or any of 6, 9, 14, 20, 30, 34, 39 | |

The Pi's GPIO pins use 3.3 V logic. SPI runs in mode 0.

Reset and beam update can be moved to any free GPIO. If you move them, give the new GPIO numbers in `RaspberryPins` or the board file, as shown below.

Describe how your board is wired with `RaspberryPins`. GPIO numbers are BCM numbers, and `None` means a pin isn't connected:

```python
from sivers_api import Stampede
from sivers_api.spi.spi_raspberry import SPI_Raspberry, RaspberryPins
from sivers_api.enums import BFIC

pins = RaspberryPins(reset=6, beam_up=13)          # the defaults
spi = SPI_Raspberry(csn=0, bfic=BFIC.STAMPEDE, pins=pins)    # chip on CE0 (/dev/spidev0.0)
chip = Stampede(spi_obj=spi)
chip.init()
```

The wiring can also live in a small board file, so scripts don't hard-code pin numbers:

```toml
# my_board.toml
reset = 6
beam_up = 13
```

```python
spi = SPI_Raspberry(csn=0, bfic=BFIC.STAMPEDE, pins="my_board.toml")
```

A second chip goes on CE1 (`csn=1`) with the same `pins`. Chip selects beyond CE1 need a device-tree overlay that adds them.

Several chips can share one SPI interface. Create it once and hand it to each chip. This works the same with either interface:

```python
from sivers_api import Stampede
from sivers_api.spi.spi_ftdi import SPI_FTDI
from sivers_api.enums import BFIC

spi = SPI_FTDI(csn=0, bfic=BFIC.STAMPEDE)    # or SPI_Raspberry(csn=0, bfic=BFIC.STAMPEDE, pins=pins)
chip0 = Stampede(chip_id=0, spi_obj=spi)
chip1 = Stampede(chip_id=1, spi_obj=spi)
```

Use `Stampede(fake_spi=True)` to try scripts without hardware. For any other SPI hardware, see [custom_spi.md](../custom_spi.md).

---

## Signal routing

The `path` interface connects channels to beam ports and powers up everything in between.

```python
chip.path.single("h0", "b0")            # one channel ↔ one beam
chip.path.enable(["h0", "h1"], "b0")    # several channels ↔ one beam
chip.path.enable_all("h", "b0")         # all H channels ↔ b0

print(chip.path.active)                 # current routing

chip.path.disable_single(channel="h0")  # remove one channel
chip.path.disable_all()                 # power everything down
```

See [setups.md](setups.md) for complete TX and RX examples, including dual-beam and sub-array setups.

---

## Power detectors and temperature sensor

Both chips have a power detector (PD) on every channel and beam port, plus an on-die temperature sensor. All of them are read through `chip.adc`.

PD sources use the same names as path routing: `"h0"`–`"h3"`, `"v0"`–`"v3"`, `"b0"`, `"b1"` (case-insensitive).

### Read the chip temperature

The temperature sensor needs the center bias, so enable that first.

```python
from sivers_api import Stampede

chip = Stampede()
chip.init()
chip.bias.enable_center()

print(chip.adc.get_temp())           # e.g. 31.4  (°C)
print(chip.adc.get_temp(reps=5))     # median of 5 readings
print(chip.adc.get_temp(raw=True))   # raw 8-bit ADC code (0-255)
```

`get_temp()` turns the sensor on the first time it is called. If the ADC code is stuck at 0 or 255, it logs a warning and returns `None`.

The °C conversion assumes the default sensor trim (`tcoc=2`, `tcsc=8`). To keep the factory eFuse trim instead, enable the sensor yourself with `chip.adc.enable_temp(tcoc=None, tcsc=None)`. Read the result with `raw=True`, because the °C conversion doesn't apply to that trim.

### Read a power detector

```python
chip.path.single("h0", "b0")             # signal on the path you want to measure

print(chip.adc.get_pd_data("h0"))         # raw 8-bit PD code (0-255)
print(chip.adc.get_pd_data("b0", reps=5)) # median of 5 readings
```

`get_pd_data()` turns the detector on if it is off. To set the PD gain control (0–3), enable the detector yourself before reading:

```python
chip.adc.enable_pd("v2", gc=1)
print(chip.adc.get_pd_data("v2"))
```

### Read every power detector

```python
print(chip.adc.read_all_pd(reps=3))
# {'H0': 42, 'V0': 3, 'H1': 40, ..., 'B0': 118, 'B1': 2}
```

### Turn them off

```python
chip.adc.disable_pd("h0")   # one detector
chip.adc.disable_pd()       # all detectors
chip.adc.disable_temp()
```

PD values are raw ADC codes. There is no conversion to dBm yet.

---

## Reset

`chip.reset()` re-applies the eFuse sequence and clears all path state. Re-apply routing afterwards.

```python
chip.reset()
chip.path.enable_all("h", "b0")
```

`chip.reset()` and `chip.init()` also park the cal RTPS pointers, see [Beam table](#beam-table).

---

## Beam table

`chip.beam_table` sets the attenuation and phase of each front end, the calibration attenuators and the common attenuator. Channels and beams use the same names as path routing (`"h0"`–`"v3"`, `"b0"`, `"b1"`). Every `set_...` function returns the value read back from the chip.

The beam table works with the USB-SPI adapter and the Raspberry Pi interface. A custom interface needs a `beam_sel()` method, see [custom_spi.md](../custom_spi.md).

```python
chip.beam_table.set_common_atten("b0", 10)          # common attenuator of beam 0, 0-63

chip.beam_table.set_fe_atten("h0", "b0", 20)        # front-end attenuator, 0-127
chip.beam_table.set_fe_phase("h0", "b0", 100)       # front-end phase, 0-511
print(chip.beam_table.get_fe_atten("h0", "b0"))
print(chip.beam_table.get_fe_phase("h0", "b0"))

chip.beam_table.set_cal_atten("h0", "b0", 5)        # amplitude cal attenuator, 0-15 (0.25 dB steps)
chip.beam_table.set_cal_rtps_atten("h0", "b0", 5)   # cal RTPS attenuator, 0-15
```

### Beam sets

The table holds 1024 beam sets of 4 channel entries at `0x0000`–`0x0FFF`; the entry of set `s`, channel `c` is at `s * 4 + c`. An entry holds the front-end attenuator [6:0] and the coarse phase [13:7]; H and V of a channel share it. Each front end has a pointer that selects the set it loads on a beam update. The front-end functions take a `beam_set` (default 0), write that set and point the front end at it:

```python
chip.beam_table.set_fe_atten("v2", "b1", 40, beam_set=7)   # writes set 7 and points v2 / beam 1 at it
chip.beam_table.select("v2", "b1", beam_set=0)             # point it back at set 0
```

The phase code is coarse × 4 + fine: the 7 coarse bits go in the beam table entry, the 2 fine bits in the channel's phase calibration registers.

### Reserved sets 1022 and 1023

Beam 0's cal RTPS attenuation is loaded through a third pointer per channel and polarisation, from bits [3:0] of the entry it points at. All pointers start at set 0, so beam 0's front-end attenuation in set 0 would also act as its cal RTPS attenuation. The API therefore keeps these pointers on two reserved sets: H on set 1022 (`0x0FF8`–`0x0FFB`) and V on set 1023 (`0x0FFC`–`0x0FFF`).

- Beam sets 0–1021 are free for beams; the functions refuse 1022 and 1023.
- `set_cal_rtps_atten(..., "b0", ...)` writes the channel's reserved entry. Beam 1's cal RTPS attenuation is a normal register.
- `chip.init()` and `chip.reset()` set the reserved entries to 0 and point the cal RTPS pointers at them. Each pointer has its own select command, so moving a front end's pointer leaves its cal RTPS pointer where it is.

### Loading a whole table

`chip.beam_table.load_table_csv(path)` loads a beam book CSV and `commit_table()` writes beam sets 0–1021 to the chip:

```csv
beam,quad,attenuator_setting,phase_shifter_setting,Phase_loss_cal
0,0,20,25,0
0,1,20,25,0
```

`phase_shifter_setting` is the coarse phase (7 bits). The CSV loading is not fully tested yet.
