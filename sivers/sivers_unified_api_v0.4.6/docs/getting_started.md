# Getting started — writing scripts with sivers_api

This guide covers the parts of the API that work the same on every chip. See [installation.md](installation.md) first if the package isn't installed yet.

## 1. Create and initialise a chip

```python
from sivers_api import Stampede, Blueway

chip = Stampede()          # chip_id defaults to 0
chip.init()                # reset chip, read all registers, apply eFuse sequence
```

Pass `fake_spi=True` to the constructor when no hardware is connected. Every register access is then printed instead of sent, which is useful for trying out scripts.

To drive the chip through SPI hardware the package doesn't support out of the box, write your own interface class: see [custom_spi.md](custom_spi.md).

`init()` must be called before reading or writing anything. It leaves the chip in a known state ready for configuration.

---

## 2. Reading and writing fields

Fields are the primary interface. Names come directly from the register map.

```python
# Read a field (always fetches from hardware)
val = chip.fields.rd("some_field")

# Write a field (commits to hardware immediately by default)
chip.fields.wr("some_field", 0x3)

# Convenience bit operations
chip.fields.set("some_field", 0b01)   # OR mask into field
chip.fields.clr("some_field", 0b01)   # AND-NOT mask from field
chip.fields.toggle("some_field", 0b11)
chip.fields.step("some_field", 1)     # increment
```

You can also use `[]` getitem access, which is useful for quick interactive exploration or when batching writes:

```python
val = chip.fields["some_field"]      # returns the locally cached value — no SPI read
chip.fields["some_field"] = 0x3      # updates local cache and marks register as dirty
chip.commit()                        # flushes all dirty registers to hardware in one go
```

The key difference from `.rd()` / `.wr()` is that `[]` never touches hardware on its own:
- **Read** `[]` — returns what is in the local cache from the last `init()`, `reset()`, or `.rd()` call.
- **Read** `.rd()` — always does a live SPI read first, then returns the updated value.
- **Write** `[]=` — stages the change locally. Nothing is sent to the chip until `chip.commit()` is called (or auto-commit sends it automatically).

```python
val = chip.fields.rd("some_field")   # SPI read → updates cache → returns value
val = chip.fields["some_field"]      # returns cache as-is, no SPI
```

The returned value also supports in-place bit operators, which read-modify-write the cache:

```python
chip.fields["some_field"] |= 0b01    # set bit 0
chip.fields["some_field"] &= ~0b10   # clear bit 1
chip.fields["some_field"] ^= 0b11    # toggle bits 0 and 1
chip.commit()
```

---

## 3. Reading and writing registers

Use register access when you need to work below the field level, or with addresses not in the register map.

The examples below use `ADDR` for a register address from your chip's register map, for example:

```python
ADDR = 0x1034    # Cloudchaser: ch0_pd_gc
```

```python
# By register name
val = chip.regs.rd("REG_NAME")
chip.regs.wr("REG_NAME", 0xABCD)

# By address
val = chip.regs.rd(ADDR)
chip.regs.wr(ADDR, 0xABCD)

# Bit helpers
chip.regs.set(ADDR, 0x0001)    # set bits
chip.regs.clr(ADDR, 0x0001)    # clear bits

# Getitem works here too, by address or by register name.
# Like fields[], this only touches the local cache — no SPI transaction happens
# until chip.commit() is called. This makes it easy to stage multiple changes
# and send them in one burst.
raw = chip.regs[ADDR]              # read from local cache
chip.regs[ADDR] = 0xABCD           # stage a write
chip.regs["REG_NAME"] = 0xABCD       # same, by name

# In-place operators perform a cached read-modify-write
chip.regs[ADDR] |= 0x0006          # set bits 1 and 2
chip.regs["REG_NAME"] &= ~0x0001     # clear bit 0
chip.commit()                        # send all staged changes to hardware
```

`rd()` and `wr()` also work for addresses that aren't in the register map. `chip.regs[...]` only works for registers in the map, because it reads and writes the local cache of the map.

### Descriptions from the register map

`help()` returns the description from the register map as a string, and `info()` returns the whole map entry as a dict (for example to build a GUI). Neither touches the hardware.

```python
print(chip.fields.help("some_field"))     # the field's description
print(chip.fields["some_field"].help())   # same, from a field value
print(chip.regs.help(ADDR))               # a register: one line per field, by address or name
print(chip.regs[ADDR].help())             # same, from a register value

entry = chip.fields.info("some_field")
# {'name', 'register', 'addr', 'msb', 'lsb', 'width', 'type', 'default', 'description', 'signal', 'sheet'}
reg = chip.regs.info(ADDR)
# {'name', 'addr', 'group', 'description', 'fields': [one field entry per field]}
```

---

## 4. Batching writes (auto-commit)

By default every write goes to hardware immediately (`auto_commit=True`). For bulk configuration, disable auto-commit and flush once at the end:

```python
chip.cfg.set_auto_commit(False)

chip.fields.wr("field_a", 1)
chip.fields.wr("field_b", 2)
chip.fields.wr("field_c", 3)

chip.commit()                  # sends all pending writes in address-sorted bursts

chip.cfg.set_auto_commit(True)
```

Check what is pending before committing:

```python
pending = chip.pending()       # returns set of dirty register names
```

---

## 5. Reset

`reset()` issues a hardware reset and re-applies the eFuse sequence. Any configuration made since `init()` is lost, so re-apply it afterwards.

```python
chip.reset()
```

---

## 6. Debugging

Dump all field values to the console (pass `update=True` to refresh from hardware first):

```python
chip.fields.dump(update=True)
chip.fields.dump(save_to_file=True, filename="fields.csv")
```

Dump raw register values over an address range:

```python
chip.regs.dump(start=0x1000, stop=0x1203)                                    # Cloudchaser
chip.regs.dump(start=0x1000, stop=0x1203, save_to_file=True, filename="regs.csv")
```

Files saved with `save_to_file=True` are written to a `dumps/` folder in the current directory.

---

## Chip guides

Everything chip-specific — signal routing, frequency setup, power detectors and temperature readout — is described in the guide for your chip:

- **Cloudchaser** (Stampede TX, Blueway RX): [cloudchaser/overview.md](cloudchaser/overview.md)

