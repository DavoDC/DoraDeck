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
- Remote access to a local Home Assistant should go through a private tailnet, not port forwarding.
- Any change to the robot's hardware, such as adding an Ethernet path, can void the warranty. See RobotFacts.md.

## Worked example: TP-Link TL-WR902AC (hardware V4.40, EU)

- The model's datasheet lists "Enable/Disable Wireless Radio", and its admin menu is split per band (`Wireless 2.4GHz/5GHz`), so each band is set up on its own page. Transmit Power (High, Middle, Low) sits on each band's Wireless Advanced page.
- The side Mode Switch has three positions: `Share ETH` (router), `Share Hotspot`, and `AP/Rng Ext/Client`. Use the last one, then pick "Access Point" in the web Quick Setup at `http://tplinkwifi.net`.
- Its single 10/100 Ethernet port acts as a LAN port in access point mode, so it connects to the powerline adapter. With the default Smart IP setting it takes an address from the main router.
- Security options are WPA/WPA2 only (no WPA3): use WPA2-PSK.

## Status

These steps are a general approach. Whether a given access point can disable a band or lower its power depends on the model and its firmware, so check the admin page of the exact unit before relying on it.
