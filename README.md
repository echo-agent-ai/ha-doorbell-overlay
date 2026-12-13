# Doorbell Overlay

Show a UniFi Protect doorbell ring in the corner of an Android TV that's
already on. Home Assistant sends a fresh snapshot and live video frames to
one paired receiver. The silent overlay lasts up to 15 seconds from the
first image. Rings during standby are skipped.

**You need a compatible Doorbell Overlay receiver (DBO1) already installed
on the TV.** This repository provides only the Home Assistant integration.
A stock Android TV or Cast target cannot receive these frames on its own.

## What you need

- Home Assistant Core 2026.12.2 or newer.
- A UniFi Protect doorbell event entity and Protect cameras for the
  snapshot and live view. For live video, Home Assistant must be able to
  open a Protect RTSPS stream at a private IP address.
- A TV remote entity that reports `on` during viewing and leaves `on`
  in standby. Check both states before setting up the automation.
- A trusted local network. The receiver needs permission to appear over
  other apps. Some TV apps block overlays.

## Install and pair

1. In Home Assistant, go to **Settings → Marketplace → Add from link**.
   Connect GitHub if prompted. Paste `https://github.com/echo-agent-ai/ha-doorbell-overlay`
   and select **Add**. If asked for a type, choose **Integration**.
   Open the repository and install the release. Follow any restart prompt.
2. Start the receiver on the TV. In **Settings → Devices & services → Add
   integration**, choose **Doorbell Overlay** (**Deurbel in beeld** in Dutch).
3. Enter the TV's local IP address and receiver port (default `38765`).
   Select your doorbell event, TV remote, snapshot camera and live camera.
4. Compare the entire certificate fingerprint on both screens. Only if they
   match, open pairing on the TV, confirm the match in Home Assistant and
   enter all six digits of the one-time code. Keep the receiver screen open
   until pairing completes.

## Show a ring

Create an automation under **Settings → Automations & scenes**. Use
**Restart** mode so a new ring replaces the previous one.

- **Trigger:** Doorbell rang (`doorbell.rang`), targeting the same doorbell
  event entity you selected during setup.
- **Condition:** the selected TV remote's state is exactly `on`.
- **Action:** Doorbell Overlay: Show current ring (`doorbell_overlay.show`).
  Set **Event ID** to `{{ trigger.to_state.attributes.event_id }}`.

Test by ringing the doorbell while watching TV. **Run actions** alone does
not supply a ring ID. The integration ignores duplicate and stale events.
If video stops, the receiver can show the snapshot from that ring. If no
image arrives within three seconds of the ring, nothing appears.

## Privacy and removal

Home Assistant processes images in memory and sends JPEGs over TLS to the
paired TV. Camera URLs and credentials stay in Home Assistant. The TV's
certificate is pinned at pairing. The separate Protect stream accepts a
self-signed certificate without verifying its identity; use it only on a
trusted LAN. If the TV fingerprint changes, verify the receiver before
pairing again.

To disconnect, disable the automation, stop and unpair the receiver on
the TV, then remove the Doorbell Overlay entry under **Devices & services**.
Uninstall the integration in **Marketplace** and follow any restart prompt.
