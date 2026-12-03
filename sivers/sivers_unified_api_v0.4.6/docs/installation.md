# Installation

## Requirements

> **Python 3.13 or later is required.** Earlier versions are not supported.

- The wheel file from the `whl/` folder of this release
- An SPI interface to the chip:
  - **USB-SPI adapter on Windows.** The drivers are bundled in the package, so nothing else needs installing.
  - **Raspberry Pi**, any model including the Pi 5 (Cloudchaser only), with the `raspberrypi` option, see [below](#raspberry-pi)
- No hardware at all for trying out scripts: every chip accepts `fake_spi=True`

There are 2 installation options:

## 1. Using uv — for virtual environment based

uv manages a self-contained virtual environment and keeps dependencies isolated from your system Python. Install uv first if you haven't already (see the [official docs](https://docs.astral.sh/uv/getting-started/installation/)):

```powershell
# Windows
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

```bash
# Linux / macOS
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Create a project and add the package:

```powershell
uv init my_project
cd my_project
uv add C:\path\to\sivers_unified_api-0.4.6-py3-none-any.whl
```

Run your scripts:

```powershell
cd my_project
uv run my_script.py
```

---

## 2. Using pip — system Python install

Installs the package globally into your Python installation. No virtual environment required, but dependencies are shared with everything else on the system.

```powershell
cd C:\path\to\
pip install sivers_unified_api-0.4.6-py3-none-any.whl
```

---

## Raspberry Pi

On a Raspberry Pi, install the package with the `raspberrypi` option. This adds the SPI and GPIO libraries the Pi needs (`spidev` and `gpiod`). Without it, those libraries are left out, which is what you want on Windows.

Use 64-bit Raspberry Pi OS. On 32-bit Pi OS, numpy and pandas have to be compiled on the Pi itself, which takes a long time.

### 1. Enable SPI

SPI is switched off on a fresh Raspberry Pi OS install. Turn it on with `raspi-config`, either from the menu (**Interface Options → SPI → Yes**) or in one command:

```bash
sudo raspi-config nonint do_spi 0     # 0 = enable
sudo reboot
```

Alternatively, add this line to `/boot/firmware/config.txt` and reboot. On releases before Bookworm the file is `/boot/config.txt`.

```ini
dtparam=spi=on
```

After the reboot, the SPI devices should exist:

```bash
ls /dev/spidev*
# /dev/spidev0.0  /dev/spidev0.1
```

These are chip selects CE0 and CE1, enough for two chips. No other device-tree overlay is needed.

### 2. Check permissions

Scripts need access to the SPI devices (`/dev/spidev*`) and the GPIO chip (`/dev/gpiochip*`). Raspberry Pi OS gives these to the `spi` and `gpio` groups. The user created during installation is already in both, so on a standard setup there is nothing to do. Check with:

```bash
groups                                    # should include spi and gpio
```

If either group is missing, add your user and then log out and back in. Group changes only apply to new login sessions.

```bash
sudo usermod -aG spi,gpio $USER
```

Don't run your scripts with `sudo` to get around permissions. Fix the groups instead.

If you run a script as a systemd service, give the service the same groups:

```ini
[Service]
User=<your user>
SupplementaryGroups=spi gpio
```

On other Linux distributions for the Pi, such as Ubuntu, these groups may not exist. Create them and the matching device rules once:

```bash
sudo groupadd -f spi && sudo groupadd -f gpio
echo 'SUBSYSTEM=="spidev", GROUP="spi", MODE="0660"
SUBSYSTEM=="gpio", KERNEL=="gpiochip*", GROUP="gpio", MODE="0660"' | sudo tee /etc/udev/rules.d/99-spi-gpio.rules
sudo udevadm control --reload && sudo udevadm trigger
sudo usermod -aG spi,gpio $USER
```

### 3. Install build tools

`spidev` is compiled during installation:

```bash
sudo apt install python3-dev build-essential
```

### 4. Install the package

Install it with the `raspberrypi` option. Raspberry Pi OS only allows pip inside a virtual environment, so use uv or a venv:

```bash
# uv
uv add ./sivers_unified_api-0.4.6-py3-none-any.whl --extra raspberrypi

# pip, inside a virtual environment
python3 -m venv .venv && source .venv/bin/activate
pip install "sivers_unified_api-0.4.6-py3-none-any.whl[raspberrypi]"
```

The virtual environment needs no special permissions of its own. Scripts run with your user's access to SPI and GPIO.

Connecting a chip to the Pi is described in [cloudchaser/overview.md](cloudchaser/overview.md#raspberry-pi).

---

Continue with [getting_started.md](getting_started.md).
