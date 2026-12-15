# Keeping a 2.4 GHz-only robot on its own network

A robot vacuum that only supports 2.4 GHz Wi-Fi and has no Ethernet port still needs a Wi-Fi network near its base station. This note describes the general approach to giving it one without opening the robot or changing the main network.

## Why a dedicated access point

- A small wireless access point wired to the home network can provide the 2.4 GHz network the robot needs, with the wire carried by a powerline or Ethernet run.
- Use the access point in access point (bridge) mode, not router mode, so it does not hand out addresses or fight the main router's DHCP server.
- Powerline adapters only carry the wire. The robot still needs Wi-Fi close to its base station.

## Limiting the coverage

- Disable the 5 GHz radio if the access point allows it. If the device has one band switch, use it. If not, give each band a different network name and pair the robot only to the 2.4 GHz name, so nothing band-steers.
- Lower the transmit power so the signal stays about one room wide. Test the result near the base station and a few metres away.
- Use WPA2 with a long passphrase. Treat MAC address filtering as a weak extra step, not a security boundary.
- Check the access point's firmware version. Some models have different options under the same product name.

## What isolation does and does not do

- The robot talks to the vendor cloud over the internet, so blocking its internet access would stop app and cloud control. Isolation here is about limiting which local devices the robot can reach, not cutting its internet access.
- Remote access to a local Home Assistant should go through a private VPN or an authenticating reverse proxy, not port forwarding.
- Any change to the robot's hardware, such as adding an Ethernet path, can void the warranty. See RobotFacts.md.

## Worked example: TP-Link TL-WR902AC (hardware V4.40, EU)

- The model's datasheet lists "Enable/Disable Wireless Radio", and its admin menu is split per band (`Wireless 2.4GHz/5GHz`), so each band is set up on its own page. Transmit Power (High, Middle, Low) sits on each band's Wireless Advanced page.
- The side Mode Switch has three positions: `Share ETH` (router), `Share Hotspot`, and `AP/Rng Ext/Client`. Use the last one, then pick "Access Point" in the web Quick Setup at `http://tplinkwifi.net`.
- Its single 10/100 Ethernet port acts as a LAN port in access point mode, so it connects to the powerline adapter. With the default Smart IP setting it takes an address from the main router.
- Security options are WPA/WPA2 only (no WPA3): use WPA2-PSK with AES, and disable WPS on both bands.
- The admin page is reached over the wired home network, so it can be managed from any PC or phone on the home LAN, even out of the box's Wi-Fi range.
- LEDs can be kept permanently off with `System Tools > LED Control`: tick Night Mode and set the off time 00:00 to 23:59 (set the clock first under Time Settings).
- If a PC suddenly sees only the 5GHz network after a reboot, replug its USB Wi-Fi adapter before changing router settings.

## Status

These steps are a general approach. Whether a given access point can disable a band or lower its power depends on the model and its firmware, so check the admin page of the exact unit before relying on it.
