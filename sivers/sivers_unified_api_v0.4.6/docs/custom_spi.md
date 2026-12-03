# Using your own SPI interface

Every chip object talks to the hardware through an **SPI interface** object. The package includes interfaces for the adapters listed in your chip guide, and `fake_spi=True` gives one that needs no hardware.

To use something else, write a small class and pass it to the chip as `spi_obj`. That could be your own USB-SPI adapter, a test system, or a connection to a remote machine. Everything else in the API then works unchanged on top of it: fields, registers, routing, ADC readout.

---

## 1. Write the class

Derive from `SPIReq` and implement its methods. The example below keeps the registers in memory instead of talking to hardware, so it runs anywhere. Replace each method body with calls to your own adapter.

```python
from sivers_api.enums import BFIC
from sivers_api.spi.spi_spec import SPIReq

class MySPI(SPIReq):
    compatible_bfic = list(BFIC)            # the chips this interface can drive

    def __init__(self, csn=0, quiet=True, bfic=None):
        super().__init__(csn, quiet, bfic)  # checks bfic against compatible_bfic
        self.registers = {}                 # stand-in for your hardware

    # --- register access: used for everything ---
    def wr(self, chip_id, addr, data):
        self.registers[addr] = data

    def rd(self, chip_id, addr):
        return self.registers.get(addr, 0)

    def wr_ext(self, chip_id, start_addr, data):
        for i, value in enumerate(data):     # consecutive registers from start_addr
            self.wr(chip_id, start_addr + i, value)

    def rd_ext(self, chip_id, start_addr, length):
        return [self.rd(chip_id, start_addr + i) for i in range(length)]

    # --- verified writes: used by chip.commit(verify=True) ---
    def verify_wr(self, chip_id, addr, data, retry=10):
        for attempt in range(1, retry + 1):
            self.wr(chip_id, addr, data)
            readback = self.rd(chip_id, addr)
            if readback == data:
                break
        return readback, attempt

    def verify_wr_ext(self, chip_id, start_addr, data, retry=10):
        for attempt in range(1, retry + 1):
            self.wr_ext(chip_id, start_addr, data)
            readback = self.rd_ext(chip_id, start_addr, len(data))
            if readback == data:
                break
        return readback, attempt

    # --- chip control ---
    def reset(self, clocks=1200):
        pass                                # hardware reset, see "What each method must do"

    def adc_capture(self, chip_id):
        pass                                # start an ADC conversion

    # --- never called by the library; implement them or raise ---
    def init(self, speed):
        pass

    def soft_reset(self, chip_id):
        raise NotImplementedError

    def beam_up(self):
        raise NotImplementedError

    def close(self):
        pass
```

`compatible_bfic` is required; a class without it is refused when it's defined. `list(BFIC)` means every chip in the package. To limit the interface to certain chips, list their `BFIC` values instead.

---

## 2. Pass it to the chip

Create the interface with the `BFIC` value of the chip it drives, and hand it to the chip as `spi_obj`:

```python
from sivers_api import Stampede
from sivers_api.enums import BFIC

chip = Stampede(spi_obj=MySPI(csn=0, bfic=BFIC.STAMPEDE))   # Cloudchaser: BFIC.STAMPEDE or BFIC.BLUEWAY
chip.init()
```

Several chips can share one interface object, the same way as with the built-in interfaces: give each chip its own `chip_id`.

---

## What each method must do

| Method | Called by the library | Must |
|---|---|---|
| `wr(chip_id, addr, data)` | yes | write one 16-bit register |
| `rd(chip_id, addr)` | yes | return one 16-bit register as an `int` |
| `wr_ext(chip_id, start_addr, data)` | yes | write `len(data)` consecutive registers starting at `start_addr`. Pending changes are committed this way in bursts. |
| `rd_ext(chip_id, start_addr, length)` | yes | return `length` consecutive registers as a list of `int` |
| `verify_wr(...)`, `verify_wr_ext(...)` | for `chip.commit(verify=True)` | write, read back, retry up to `retry` times, and return `(readback, attempts)` |
| `reset(clocks=1200)` | by `chip.init()` and `chip.reset()` | reset the chip so it reloads its defaults: reset pulse, then `clocks` SPI clock cycles with chip select inactive. The chip passes the count it needs; see your chip's section below |
| `adc_capture(chip_id)` | by power detector and temperature readout | start an ADC conversion, see your chip's section below |
| `beam_up()`, `beam_sel(chip_id, beam_index, idx_id)` | by beam table functions | `beam_up()`: pulse the beam update. `beam_sel()` (optional, not abstract): point beam table pointer `idx_id` at beam set `beam_index`. Without them, the beam table functions aren't available |
| `init(speed)`, `soft_reset(chip_id)`, `close()` | no | may raise `NotImplementedError` if your interface can't do them |

The signatures must match the ones above, because the library calls them with these arguments. `chip_id` selects which chip on a shared bus a command is for.

---

## Chip-specific details

### Cloudchaser (Stampede, Blueway)

**SPI settings:** mode 0 (clock idles low, data sampled on the rising edge). 1 MHz is the tested default.

**Frame format.** Every transfer, with chip select active, is:

| Field | Bits | |
|---|---|---|
| start bit | 1 | always `1` |
| chip ID | 8 | the `chip_id` argument |
| command | 7 | see below |
| data | 16 per word | one or more 16-bit words |

Each field is sent least-significant bit first. Commands:

| Command | Value | Data |
|---|---|---|
| `LOAD_POINTER` | 0 | one word: the register address |
| `READ_REGISTER` | 1 | one word per register to read; the chip returns them on MISO during these bits, LSB first |
| `WRITE_REGISTER` | 2 | one word per register to write |
| `ADC_CAPTURE` | 4 | one word of zeros |

- **Reading or writing a register:** send `LOAD_POINTER` with the address, then `READ_REGISTER` or `WRITE_REGISTER`.
- **Bursts (`rd_ext`/`wr_ext`):** the pointer advances by one register per word, so one `READ_REGISTER`/`WRITE_REGISTER` frame with several words covers consecutive registers.

**`reset()`:**
1. Pulse the chip's reset line low for about 1 ms, if your board has it wired.
2. Send `clocks` clock cycles **with chip select inactive**. Cloudchaser chips ask for 1200.

The chip finishes its reset during the next transfers. Bit 0 of register `0x1003` reads 0 once it's done.

**`adc_capture()`:**
1. Send the `ADC_CAPTURE` frame (32 clocks, chip select active).
2. Release chip select, then send about 3600 clock cycles **with chip select inactive** to run the conversion.

Clocking the conversion inside the same chip-select frame as the command doesn't convert: the results stay 0.

**Reference implementation:** the Raspberry Pi interface implements all of this, in `sivers_api/spi/spi_raspberry.py` and `sivers_api/lib/raspberry/common/bus.py`.
