# Changelog

All notable changes to this integration are listed here.

## 0.1.0 - 2026-12-22

First version, tested on an EcoDevices 3 with firmware 1.4.0 and one X-8R extension.

- Setup from the user interface, automatic discovery on the local network, reauthentication and reconfiguration.
- Clamp inputs: power, current, apparent power, power factor.
- Linky teleinformation, standard and historic modes: every label of the frame, Tempo colours.
- Counters: energy or water index, cost in euros, consumption and cost since midnight, flow of water pulse inputs.
- State of the four pulse inputs, as binary sensors.
- Webhook for an immediate reading, to be called by a push of the device.
- Configure button with a menu to add, modify or remove pushes of the device, each with one scene and the rules that send it when a relay or an input changes, and removes them again. One push follows six relays or inputs at most; more need another push. Nothing is remembered in Home Assistant: what is set is read on the device each time.
- Diagnostic sensor that tells when the device marks one of its tables as corrupted; the diagnostics list how full each table is.
- Firmware update entity: the version installed, and the latest one read in the list of files of the GCE download site, as the web interface of the device does.
- Debug log of every request to the device, without the API key nor the address of the webhook.
- Tariffs per kWh entered on the device.
- Current weather of the device dashboard, disabled by default.
- Relays of the EcoDevices 3 and of its X-8R extensions, each X-8R as a device of its own, followed when added or removed while running.
- Diagnostic sensors and a downloadable diagnostics file without the API key, the address or the meter identifiers.
- The device is read every 10 seconds; counters, totals of the day and memory are read less often.
- English and French translations.
