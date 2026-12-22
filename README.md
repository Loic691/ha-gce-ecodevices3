# GCE EcoDevices 3 Integration for Home Assistant

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://github.com/hacs/integration)
[![Release](https://img.shields.io/github/v/release/Loic691/ha-gce-ecodevices3)](https://github.com/Loic691/ha-gce-ecodevices3/releases/latest)
[![Hassfest](https://github.com/Loic691/ha-gce-ecodevices3/actions/workflows/hassfest.yml/badge.svg)](https://github.com/Loic691/ha-gce-ecodevices3/actions/workflows/hassfest.yml)
[![Tests](https://github.com/Loic691/ha-gce-ecodevices3/actions/workflows/tests.yml/badge.svg)](https://github.com/Loic691/ha-gce-ecodevices3/actions/workflows/tests.yml)
[![License: Apache 2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Home Assistant](https://img.shields.io/badge/Home_Assistant-2026.12+-41BDF5.svg?logo=home-assistant)](https://www.home-assistant.io/)
[![Community Forum](https://img.shields.io/badge/Community-Forum_HACF-41BDF5.svg)](https://forum.hacf.fr/t/gce-ecodevice-3-rt3/85171)
[![Discussions](https://img.shields.io/badge/Community-Discussions-blue.svg)](https://github.com/Loic691/ha-gce-ecodevices3/discussions)
[![Donate](https://img.shields.io/badge/Donate-PayPal-00457C.svg?logo=paypal)](https://paypal.me/loic691ha)

**Local, cloud-free** Home Assistant integration for the GCE Electronics EcoDevices 3 energy monitor: clamp inputs, Linky teleinformation, counters, relays and X-8R extensions, straight from the device's own API.

<p align="center">
  <a href="https://shop.gce-electronics.com/fr/gestionnaires-d-energie/2120-gestion-energie-ecodevices-3-3760309690742.html"><img src="docs/ecodevices3.png" alt="GCE EcoDevices 3" width="360"></a>
</p>

Picture and product information: [GCE Electronics](https://www.gce-electronics.com). The picture comes from the manufacturer's website, with its background removed; it remains the property of GCE Electronics and is not covered by the license of this repository.

---

> [!IMPORTANT]
> ## Third-party integration
> This is a community project. It is **not developed, endorsed or supported by GCE Electronics**. Do not contact GCE for support about this integration: use the [issue tracker](https://github.com/Loic691/ha-gce-ecodevices3/issues) instead.

> [!NOTE]
> ## One device, set up from the interface
> The integration creates **one** Home Assistant device per EcoDevices 3 (plus one per X-8R extension), names everything from what is configured on the device, and needs no YAML.

> [!WARNING]
> ## Relays switch real loads
> Relays of the EcoDevices 3 and of its X-8R extensions appear as switches. Check what is wired to a relay before using it in an automation.

---

## ⚠ Project Status

- Developed and tested against firmware **1.4.0** (web interface 1.4.1) on a single-phase installation with a Linky meter in standard mode.
- GCE products tested on real hardware:

  | Product | Status |
  |---|---|
  | EcoDevices 3 | Tested |
  | X-8R relay extension | Tested (detection, relay states and commands) |
  | Other extensions (X-4FP, X-Display…) | Not supported yet |

- The firmware of the EcoDevices 3 has several known bugs, and fixes are slow to come: the counter history bug described under [Troubleshooting](#-troubleshooting) was reported to GCE in July 2026 and is still present in firmware 1.4.0. The integration works around the ones it knows about; they are listed under [Known Limitations](#-known-limitations) and Troubleshooting.
- This work depends entirely on the HTTP API of the device, which is not a modern one and does not follow the usual REST and JSON conventions: no HTTPS, the key passed in the URL, a `202` status on plain reads, values sent as text, padded with spaces or mixed with their unit, and a documentation that does not always match what the device answers. What the integration reports can only be as reliable as that API.
- The API has inconsistencies of its own (for example, the unit codes it returns for the tariffs are not the ones of its documentation), and the MQTT client of the device cannot be relied on today as an alternative: it publishes on a fixed cycle, about every 27 seconds on the test device, and not when a value changes, which is too slow for power readings and relay states. This is why the integration polls the HTTP API.
- The API has no version number, and the units of its values are not given as a separate, structured field of the JSON. Units have already changed from one firmware to the next, notably between 1.3 and 1.4 (as observed by the author; not checked again for this integration). A firmware update can therefore bring a regression in the values reported here, for as long as GCE does not version its API.
- **Only the functions the developers of the integration use themselves have been tested on a real device** (single-phase, standard teleinformation, one X-8R extension, water pulse counter). The rest is written from the documentation. Any help is welcome: tests on other setups, feedback in the [Discussions](https://github.com/Loic691/ha-gce-ecodevices3/discussions), bug reports and pull requests.
- Historic teleinformation mode is implemented from the documentation only; it has not been tested on a real meter.
- Written against the Home Assistant integration quality scale, up to Platinum, as a specification. A custom integration cannot receive an official badge.
- Bug reports and pull requests are welcome in the [issue tracker](https://github.com/Loic691/ha-gce-ecodevices3/issues).

## ✨ Key Features

### 🔌 Clamp inputs

For each of the 8 clamp inputs: power and current, plus apparent power and power factor (disabled by default). Mains voltage and global power factor are reported for the device.

### ⚡ Linky teleinformation

| Data | Labels | Default |
|---|---|---|
| Total consumption | `EAST` | Enabled |
| Supplier indexes 1 to 10 | `EASF01` … `EASF10` | Enabled when not 0 |
| Total injection | `EAIT` | Enabled when not 0 |
| Apparent power, drawn and injected | `SINSTS`, `SINSTI` | Enabled |
| Current, voltage, current tariff | `IRMS1`, `URMS1`, `LTARF` | Enabled |
| Distributor indexes | `EASD01` … `EASD04` | Disabled |
| Subscribed power | `PREF` | Disabled |
| Historic mode indexes and measurements | `BASE`, `HCHC`, `HCHP`, `PAPP`, `IINST`, `PTEC` … | Enabled when not 0 |

**Every label of the frame is reported.** The other labels (daily maximum power, load curve, reactive energy, average voltage, tariff calendar, status register, meter address…) are created as sensors disabled by default, and a label the integration does not know is reported as the meter sends it. Each sensor name carries its label, for example `TIC EAST total consumption`.

**Tempo colours.** With a Tempo contract and a meter in standard mode, two more sensors give the colour of today and of tomorrow (blue, white or red), read in the status register of the meter (`STGE`, as described by Enedis in *Enedis-NOI-CPT_54E*). Tomorrow stays unknown until the meter announces it. These two sensors are only created when the meter announces a colour: with any other contract they do not exist, and after switching to Tempo they appear when the integration is reloaded. They are covered by automated tests but have not been tried on a real Tempo meter yet; in historic mode, the `DEMAIN` and `PTEC` labels are reported as sent.

### 📊 Counters

Every counter of the device becomes an ever-increasing index, usable in the Energy dashboard: energy in kWh, or volume in litres for a water meter on a pulse input. Counters that only repeat the teleinformation, and counters still at 0, are disabled by default.

Each counter also gets a **cost** sensor in euros. The EcoDevices 3 computes it itself from the tariffs entered in **Configuration > Tarif** (in hundredths of a cent: `1344` for 13.44 cents per kWh) and from the tariff linked to the counter; the integration only reports that running total, to the cent. With the tariff mode left on automatic, the device follows the tariff period announced by the meter. A cost sensor is disabled by default while the counter has never cost anything. Checked on electricity counters; water and gas costs were not tried on a real device.

Counters in use also report what they measured and cost **since midnight** (energy in kWh or volume in litres, and cost in euros). These totals come from the history kept by the device and are read every five minutes, only for counters that are neither a copy of the meter indexes nor still at 0.

Each tariff priced per kWh on the device also gets a sensor in EUR/kWh, disabled by default. Water and gas tariffs get none: the unit the device reports for them could not be checked.

A pulse input linked to a counter in litres also gets an instantaneous **flow** sensor, in L/min. The link is read from the device configuration (the counter the input feeds and its unit), never guessed from a name. Volume and flow depend on how the pulse input is set up on the EcoDevices 3, in **Configuration > Entrées > Impulsions**: the value entered there is the volume in litres counted for one pulse, and must match your meter (`1` for one pulse per litre, `10` for one pulse per 10 litres, `0.1` for one pulse per 100 millilitres).

### 🔌 Pulse inputs

Each of the four pulse inputs also gets a **binary sensor** with the state the device reports for it. It is named after the input, as set on the EcoDevices 3. The device is read every 10 seconds, so a short pulse is not seen: the binary sensor suits a contact that stays open or closed (a door, a detector), not the counting of pulses, which the counters do.

**Faster detection with a push.** The EcoDevices 3 can tell Home Assistant that something changed, instead of waiting for the next reading. The integration listens on a webhook: each call makes it read the device at once. The integration sets the EcoDevices 3 for you:

1. **Once, by hand, before anything else:** in the web interface of the EcoDevices 3, menu **Objects → Notification** (*Objets → Notification* in French), create a **Push** object and leave it empty: no address, no request. This first step cannot be done for you: the device lets an API key change a push, but not create one. Without it, **Configure** stops and says that no push was found.
2. In Home Assistant, open **Settings → Devices & services → GCE EcoDevices 3 → Configure**.

   > ⚠️ **Configure changes the configuration of the EcoDevices 3**: the Notification object (push) chosen is modified, and one scenario is created with its rules, two per relay or input followed.
3. A menu shows what is read on the device at that moment, each push with the sensors it follows out of six, and offers **Add a push**, **Modify a push** and **Remove a push**. Only what can be done is offered: adding needs a push the integration does not use yet, modifying and removing need one that is set. Choose **Add a push**, then the push.

   > ⚠️ **Use a push dedicated to Home Assistant.** Never take a push that already serves something else: its address, its port and its request are replaced, and whatever it did before stops working. A push that already calls another address is only taken after a warning.
4. Tick the relays of the EcoDevices 3, the relays of the X-8R extensions and the inputs to follow: **six lines at most for one push**. Inputs wired to a meter are listed apart and are not recommended: they would send a push for every pulse.
5. Confirm. The last screen says what will be written.

**Modify a push** shows the lines read on the device already ticked: change them and confirm. **Remove a push** deletes the scene and the rules of the push chosen, after a confirmation; unticking every line of a push does the same.

**One push, one scene, six triggers at most.** A relay or an input followed needs two rules, one for on and one for off, because the scenario engine cannot act on "changed" (see the limits below). A scene of the EcoDevices 3 holds 12 rules. The integration keeps to one scene per push, so that what it writes stays easy to read in the web interface of the device: one push therefore follows 6 relays or inputs.

To follow more, create one more push in the web interface of the EcoDevices 3 (**Objects → Notification**), then open **Configure** again, choose it and tick the next six lines. Each push gets its own scene, named after it. All the pushes call the same webhook; a line followed by one push is not offered to another. Following 14 lines takes 3 pushes and 3 scenes.

| Written on the EcoDevices 3 | What |
|---|---|
| The chosen push | Address and port of Home Assistant on the local network, and the request: the webhook, with the state of everything followed |
| One scene named `HA <name of the push>` (24 characters at most: the device refuses a long scene name) | The rules of that push: 12 at most, so six relays or inputs |
| Rules named `HA …` | Two for each relay or input, one for on and one for off (see the limits below) |

**Nothing is remembered in Home Assistant.** Each time **Configure** opens, it reads the pushes, the scenes and the rules on the EcoDevices 3, so a change made in the web interface of the device is seen as it is. A rule belongs to a push when its name starts with `HA ` and all it does is send that push; a scene belongs to it when it only holds such rules. Nothing else is ever changed or deleted: scenes and rules you made yourself are never touched.

When what is found for a push is not what it should be (a setup that stopped half-way, a rule deleted by hand), the push is shown with a `?` and nothing is repaired: it can only be removed, with **Remove a push**, then added again. A first setup that the device refuses half-way is undone at once: its scene and rules are removed and the push gets back the address and the request it had.

Removing a push deletes its scene and its rules. The push object itself stays on the EcoDevices 3 as it is; it is simply no longer sent.

**The request of a push holds 255 characters** (firmware 1.4.0): the device refuses one character more. Each state is sent with a short name (`?r1=ON&p2=OFF…`); the six lines of a push fit, unless the address of the webhook is unusually long. When too many lines are ticked, it says how many fit before anything is written.

**The device is written to with care.** Its scenario engine does not take a burst of changes well, so the integration:

- sends one change at a time, then waits and reads the device again: allow a few seconds for each line ticked;
- only sends what is needed: adding an input creates its two rules and deletes nothing;
- takes a rule out of its scene before deleting it, so that a scene never names a rule that is gone;
- creates the scene first: when the device refuses it, no rule was created and the push was not touched;
- notes your own scenes and rules before the first change and compares them after each one. At the first difference it **stops at once** and says so; nothing more is written;
- lets only one setup write at a time: a second **Configure** opened meanwhile is refused.

**Do not change scenes, rules or notifications in the web interface of the EcoDevices 3 while Configure is writing.** The integration never sends two changes at the same time, but it cannot stop someone else from writing at the same moment. It would see the difference and stop; it could not prevent it. Wait until Configure has finished.

**Save the configuration of the EcoDevices 3 from its web interface before the first use.** The routes used to write scenes and rules are not in the API documentation of the manufacturer.

**Turning off the periodic reading.** Once the push is in use, the reading every 10 seconds can be turned off: **Settings → Devices & services → GCE EcoDevices 3 → ⋮ → System options → Enable polling for changes**. This is a standard setting of Home Assistant. Think before doing so: a push is only sent for the relays and inputs you ticked, so powers, counters, teleinformation and water are then only refreshed when one of them changes, and a push lost on the network is never caught up.

**Limits of the scenario engine** (firmware 1.4.0). The scenario engine of the EcoDevices 3 is very limited:

- A rule cannot be triggered by the *change* of a state, only when a given state is reached. This is why the rules must be doubled, one for on and one for off, for each relay or input to follow.
- No rule can be triggered by a label of the teleinformation (TIC), which is surprising for an energy manager: the editor only offers `Tension inst` and `Indice total` for the TIC, so a change of tariff period, for example, cannot send a push. Home Assistant sees it at the next reading.
- For the same reason, the push set by the integration carries no label of the teleinformation: it only carries the state of the relays and inputs ticked.
- A comparison is made between two sources: a fixed value cannot be entered.

A single rule with several states joined by `OR` only reacts to the first one that turns on. Tested on a relay with firmware 1.4.0, with rules made by hand: Home Assistant saw the change in less than half a second. The webhook only answers calls from the local network and accepts `GET`, `POST` and `PUT`; the push is sent in plain HTTP. Calls closer than one second apart are grouped into one reading.

### 🌤 Weather

When the weather is turned on in the EcoDevices 3 dashboard, five sensors report what it shows now: temperature, humidity, pressure, wind speed and cloud cover. They are **disabled by default**. The device gets these values from an online service for the place entered in its settings: they are not measured by the device, and Home Assistant's own weather integrations are usually a better choice. The forecast of the next days and the place are not read. The route used is not in the API documentation of the manufacturer.

### 🎚 Relays and X-8R extensions

One switch per relay. Each X-8R extension is a separate device, shown as connected through the EcoDevices 3. After a command the device is read again, so the switch shows the real state.

Extensions are detected automatically: nothing has to be entered. An X-8R added to the EcoDevices 3 **afterwards** appears by itself within about 30 seconds, as a new device with its eight relays. An X-8R deleted from the EcoDevices 3 configuration is removed from Home Assistant once the device has left it out for about a minute; an X-8R that is only unplugged stays, with its relays unavailable.

**Names.** Relays, clamp inputs, pulse inputs and counters take the name given to them on the EcoDevices 3 or on the X-8R. A name is read when the integration is loaded: after renaming something on the device, reload the integration (**Settings → Devices & services → GCE EcoDevices 3 → Reload**) or restart Home Assistant to see the new name. Only the displayed name changes; the entity ID stays the same, so automations and dashboards keep working. A name you changed yourself in Home Assistant is kept as it is.

### 🩺 Diagnostics

Error status of the device and of the teleinformation input, teleinformation mode (**Standard** or **Historic**), and number of corrupted teleinformation frames.

**Firmware** is an update entity: it shows the firmware installed and tells when GCE publishes a newer one. The EcoDevices 3 has no such information itself and its API gives none: its own web interface reads, from the browser, the list of files of `download.gce-electronics.com` and looks for the highest `ED3_Vx.xx.xx.zip`. The integration does exactly what the web interface of the EcoDevices 3 does, twice a day. This way of telling an update is fragile: it rests on the names of the files of a download site, not on an API, so it stops working the day GCE renames a file or moves the list. **It is the only request of the integration that goes to the Internet**; nothing about the device or the installation is sent with it, and without Internet the entity simply shows the version installed. Nothing is installed from Home Assistant: see [Firmware update and recovery mode](#firmware-update-and-recovery-mode).

**Memory corrupted** is a problem sensor: it is on when the EcoDevices 3 marks one of its tables (scenes, rules, notifications, variables…) as corrupted, and names those tables in its attributes, with the tables that wait for the upgrade the web interface of the device offers after a firmware update. The device works that mark out when it starts, so a table damaged since then is only told after its next restart; the integration reads it when it loads, then about once an hour. The downloaded diagnostics list how full each table is.

### 🌍 Languages

English and French.

## 📦 Installation

### Via the Home Assistant Marketplace (recommended)

1. Open the Marketplace in Home Assistant and add this repository as a custom repository, category **Integration**:
   `https://github.com/Loic691/ha-gce-ecodevices3`
2. Install **GCE EcoDevices 3**.
3. Restart Home Assistant if asked to.

### Manual installation

1. Copy the `custom_components/gce_ecodevices3` folder of this repository into the `custom_components` folder of your Home Assistant configuration. The result must be `config/custom_components/gce_ecodevices3/manifest.json`, not one folder deeper.
2. Restart Home Assistant.

### Removal

1. In **Settings → Devices & services**, open **GCE EcoDevices 3** and delete the entry.
2. Remove the integration from the Marketplace, or delete the `custom_components/gce_ecodevices3` folder.
3. Restart Home Assistant.

## ⚙ Configuration

### On the EcoDevices 3

Create an API key in the web interface of the device. This key is the only thing you need to type in Home Assistant.

Optional, for an immediate reaction to relays and inputs: also create one empty **Push** object there, in the menu **Objects → Notification** (*Objets → Notification* in French). The integration fills it in for you afterwards, see [Faster detection with a push](#-pulse-inputs).

### In Home Assistant

1. Go to **Settings → Devices & services → Add integration** and choose **GCE EcoDevices 3**.
2. The integration searches the network. Pick your device from the list, or choose manual entry and give its address and port.
3. Enter the API key.

If Home Assistant has already seen the device, a **Discovered** card is offered and only asks for the API key.

### A fixed IP address is not required

The device is identified by its **MAC address**, not by its IP address. It works the same with DHCP or with a fixed address:

- when the device stops answering, the integration searches the network for it (at most every 5 minutes, and when the entry is loaded) and updates the address by itself;
- when Home Assistant sees the device at a new address, the entry is updated as well.

### About automatic discovery

The EcoDevices 3 does not announce itself with the standard mDNS or SSDP protocols. It only answers a non-standard search protocol on UDP port 30303: the announce protocol of the Microchip TCP/IP stack, the one the "Microchip TCP/IP Discoverer" tool uses. Its MAC address also starts with the Microchip prefix `00:04:A3`. This is a choice of the manufacturer, not a limit of the hardware: the device runs on an STM32H7 microcontroller (STMicroelectronics) and its firmware is built on the CycloneTCP network stack, which ships with an mDNS and DNS-SD responder that is simply not enabled in this firmware. Consequences:

- searching from **Add integration** works in every case, as long as Home Assistant and the device are on the same network segment;
- the automatic **Discovered** card relies on Home Assistant's own network watch, which only notices devices that have a name on your network. That is usually the case for a device using DHCP, and usually not for a device with a fixed address set on the device itself.

Automatic discovery works, but it is **not guaranteed**.

## 🔒 Security & Privacy

- Everything is local: Home Assistant talks to the device over your network, nothing goes to a cloud.
- The API key is stored by Home Assistant in the config entry. It is never written to the logs.
- The device API is plain HTTP and takes the key as a URL parameter. The EcoDevices 3 has no native HTTPS (firmware 1.4.0 only listens on HTTP), so the key and the data travel unencrypted on your network. Keep the device on a network you trust.

## 📖 Usage

- Add the counters and the teleinformation indexes to the **Energy** dashboard.
- Enable the sensors that are disabled by default from the device page, under the entities shown as disabled.
- Sensors report *unknown* rather than 0 when the device does not send a value; an energy index is never reported as 0, so long-term statistics are not reset.

## 🔄 How It Works (Data Update)

| Data | Read every | Notes |
|---|---|---|
| Clamp inputs, voltage, relays, teleinformation frame | 10 seconds | One request per object |
| Counters, tariffs, weather, teleinformation status | 30 seconds | They change slowly |
| Totals of the day (consumption and cost) | 5 minutes | Two requests per counter in use |
| List of extensions | 30 seconds while there is none, 10 seconds otherwise | An added or deleted X-8R is followed without reloading |
| List of counters | When the entry is loaded | Reload the entry after adding a counter on the device |

The interval is fixed. To choose your own, use the standard Home Assistant method: turn off polling in the system options of the integration entry, then call the `homeassistant.update_entity` action from an automation:

```yaml
automation:
  - alias: "EcoDevices 3: read every 30 seconds"
    triggers:
      - trigger: time_pattern
        seconds: "/30"
    actions:
      - action: homeassistant.update_entity
        target:
          entity_id: sensor.ecodevices3_voltage
```

Updating one entity refreshes all the entities of the device.

## 💡 Use Cases & Examples

### Notify when a circuit draws too much

```yaml
automation:
  - alias: "Oven left on"
    triggers:
      - trigger: numeric_state
        entity_id: sensor.ecodevices3_oven_power
        above: 1500
        for: "02:00:00"
    actions:
      - action: notify.notify
        data:
          message: "The oven has been drawing power for two hours."
```

### Switch a relay on off-peak hours

```yaml
automation:
  - alias: "Water heater on off-peak hours"
    triggers:
      - trigger: state
        entity_id: sensor.ecodevices3_tic_ltarf
    actions:
      - action: >-
          {{ 'switch.turn_on' if 'CREUSE' in trigger.to_state.state else 'switch.turn_off' }}
        target:
          entity_id: switch.ecodevices3_relay_1
```

Entity names depend on the names set on your device.

## ⚠ Known Limitations

| Limitation | Impact | Workaround |
|---|---|---|
| The device sends no push until one is set up | Values are at most 10 seconds old | None needed for energy monitoring. For relays and inputs, set a push with **Configure**: see [Faster detection with a push](#-pulse-inputs) |
| No mDNS or SSDP | Automatic discovery is not guaranteed | Use **Add integration**, which searches the network |
| Discovery uses UDP port 30303 on Home Assistant | The search fails while another program uses that port | Close the GCE scan tool if it runs on the same machine |
| Counters are read when the entry is loaded | A counter created on the device does not appear by itself | Reload the entry |
| The history route of firmware 1.4.0 sometimes sends a second, unsolicited answer | A total of the day may miss one reading: the last value is kept and the failure is counted | Nothing to do: the request is retried, then read again five minutes later. The diagnostic sensor **Daily totals read failures** (disabled by default) shows how often it happens |
| Names are read when the entry is loaded | A relay, input or counter renamed on the device keeps its old name | Reload the entry |
| The EcoDevices 3 does not know that a newer firmware exists | Its web interface reads, from the browser, the list of files of the GCE download site; the **Firmware** entity does the same, so it needs Internet access from Home Assistant | Without Internet the entity only shows the version installed |
| Counters set to m³ on the device are not read yet | A gas or water counter in m³ gets no sensor | Set the counter to litres on the EcoDevices 3, or open an issue |
| The API is not versioned and does not give units as a structured field | A firmware update may change a unit without notice, as happened between 1.3 and 1.4 | Check the values after a firmware update, and open an issue if one looks wrong |
| Three-phase installations and historic teleinformation are untested | Values may be missing | Open an issue with a diagnostic |

## 🔧 Troubleshooting

### Errors during setup

| Error | Cause | Solution |
|---|---|---|
| Cannot connect | Wrong address or port, device off, other network | Check that the web interface opens from the same network |
| Invalid API key | Key mistyped or deleted on the device | Create a new key on the device |
| Not the expected device | Another device answers at that address | Use **Reconfigure** and search again |

### The device changed address

Nothing to do in most cases: the integration finds it again. Otherwise open the entry and choose **Reconfigure**.

### Firmware update and recovery mode

This is user experience with firmware 1.4.0, not an official GCE procedure.

- A firmware update is not trivial: several files must be downloaded and uploaded: the firmware (a `.bin` file and an `.edrt` file) and the web interface package (another `.bin` file).
- After an update the web interface often shows blank pages.
- To recover, hold the **recovery** button on the front panel while powering the device on.
- In recovery mode the device takes an address **from DHCP**, even when a fixed address is set in its configuration, and serves a recovery page from which the firmware files can be uploaded.
- Once the device is back, the integration finds it at its address again by itself.

### Totals of the day are late or unknown

Firmware 1.4.0 has a bug in the route that gives the history of a counter: it sometimes answers twice to one request, and the reading fails. The bug was reported to GCE in July 2026 and is still not fixed in firmware 1.4.0. The integration retries, keeps the last total when the reading still fails, and counts the failure in the diagnostic sensor **Daily totals read failures**. A total that stays unknown after midnight means the first reading of the new day failed: it comes back by itself within five minutes. The indexes, powers and relays do not use that route and are not affected.

### Debug logging

```yaml
logger:
  logs:
    custom_components.gce_ecodevices3: debug
```

In debug, every request to the device is written: the method, the route, what is sent and the HTTP status of the answer, for readings as well as for the changes made by **Configure**, and each call received on the webhook. This is what to attach to an issue. The API key, the address of the device and the request of a push (it holds the address of the webhook) are never written, nor what the device answers. The log fills quickly: the device is read every 10 seconds.

## 🤝 Contributing

Questions, ideas and feedback go to the [Discussions](https://github.com/Loic691/ha-gce-ecodevices3/discussions); bugs go to the [issues](https://github.com/Loic691/ha-gce-ecodevices3/issues), with the diagnostics and a debug log. Pull requests are welcome. The test suite runs without a device:

```bash
python -m pytest --cov
ruff check .
mypy
```

Tests must keep passing with strict typing and full coverage of the integration.

## 📄 License

This project is licensed under the Apache License 2.0 - see the [LICENSE](LICENSE) file for details.

## ⚠ Disclaimer

**This integration is not affiliated with, endorsed by, or supported by GCE Electronics.** EcoDevices and X-8R are products of GCE Electronics. Use at your own risk.
