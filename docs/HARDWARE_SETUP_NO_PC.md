# Bringing Up a Used eBay Celigo Without the Vendor PC

Buying a surplus **Nexcelom / Cyntellect / Revvity Celigo** cytometer without its factory workstation is one of the highest-leverage ways for an early-stage startup to get whole-well brightfield + 4-channel fluorescence organoid imaging at a fraction of list price. Here is exactly what to inspect, wire up, and calibrate with **OpenCeligo**.

---

## 1. Identify Your Hardware Generation (Lumenera USB vs. AVT Pike FireWire)

Open the rear I/O panel (or trace the internal camera cable) to see which camera your unit uses:

1. **Newer Celigo S / Celigo 5-Channel (USB3 / USB2)**:
   - **Controller**: FTDI USB-IO (`0403:6001`) -> USB Type-B cable.
   - **Camera**: **Lumenera** (`1724:0645`, 2464x2056 sensor cropped to `2048x2048`).
   - **Linux dependency**: Lumenera Linux SDK (`liblucamapi.so`) — set `LUCAM_SDK_LIBRARY=/path/to/liblucamapi.so`.
2. **Older Cyntellect / Early Nexcelom Celigo (User Guide 8001619 Rev. I, Section 2.2)**:
   - **Controller**: FTDI USB-IO (`0403:6001`) -> USB Type-B cable.
   - **Camera**: **Allied Vision Technologies (AVT) Pike F-421B** (`2048x2048` Kodak CCD over **IEEE-1394b FireWire S800**).
   - **Linux hardware**: Add a cheap **$25 PCIe IEEE-1394b (TI XIO2213B) FireWire card** to your Ubuntu workstation (`sudo apt install libdc1394-25 libdc1394-dev`).
   - OpenCeligo natively supports **both** `LumeneraCameraBackend` and `AVTPikeCameraBackend` (PyLabRobot only supports Lumenera).

---

## 2. Linux USB & FireWire Permissions (No Root Required)

Create `/etc/udev/rules.d/99-celigo.rules`:

```udev
# Celigo FTDI USB-IO Controller (detach ftdi_sio so libftdi1 can claim directly)
SUBSYSTEM=="usb", ATTR{idVendor}=="0403", ATTR{idProduct}=="6001", MODE="0666"
# Lumenera Camera
SUBSYSTEM=="usb", ATTR{idVendor}=="1724", ATTR{idProduct}=="0645", MODE="0666"
# FireWire IEEE-1394 camera nodes
KERNEL=="fw*", MODE="0666"
```

Reload udev and unbind `ftdi_sio` if needed:
```bash
sudo udevadm control --reload-rules && sudo udevadm trigger
sudo modprobe -r ftdi_sio  # only if libftdi reports device busy
```

Verify attachment without moving any motors:
```bash
openceligo discover
```

---

## 3. Recovering Without `ConfigFiles/` XMLs

Unlike PyLabRobot — which fails unless you have the factory `ConfigFiles/` directory (`USBIOHardwareConfig.config`, `CalibrationConfig.xml`, `GalvoCalibrationConfig.xml`, `leaphardwarecalibration.config`) — **OpenCeligo** ships with validated factory baseline defaults **plus** a built-in **Calibration Wizard** (top header **Calibration** button):

1. Put a standard flat-bottom black-walled 96-well plate (e.g., **Corning 3603** or **Greiner 655090**) with a few cells or fiducial marks into the stage carrier (A1 at upper-left).
2. Click **Calibration → 1. Calibrate Plate Corner & Skew**: detects all 4 corner well rims in brightfield and updates `CalibratedPlateCornerX/Y` + `CalibratedPlateToStageThetaRadians`.
3. Click **Calibration → 2. Calibrate Flat-Field Shading**: captures empty-well reference frames and removes LED / F-theta lens vignetting.
4. Click **Calibration → 3. Calibrate Galvo 2D Cubic Warp**: sweeps the galvo mirrors across a voltage grid, uses FFT subpixel phase correlation to measure actual `mm` displacement, and fits the 2D cubic forward & reverse polynomials.
5. Click **Calibration → 4. Calibrate 5-Point Plate Focus Map**: measures best Z across corners + center for fast `Plate Map` autofocusing.

All calibrated values are automatically saved to `~/.openceligo/configs/celigo_config.json` and persist across restarts.
