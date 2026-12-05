# SQ7 Home Assistant Integration

A Home Assistant integration for an Allen & Heath SQ7. It reads live input-channel names from the mixer, provides a **Refresh channels** button, and exposes a name-based unmute action.

## Features

- Connects directly to the SQ; Mixing Station is not required.
- Does not ask for an SQ username or password. In the studied SQ 1.6 protocol, SQ app passwords are checked inside the client app; the control and MIDI services do not perform a username/password login. This integration does not enforce SQ user roles, so restrict network access to the mixer. See [the protocol security research](https://blog.includesecurity.com/2025/10/production-security-not-that-kind/).
- Loads channel labels when connecting and reconnects automatically after the console/network drops.
- A button and service explicitly refresh the channel list. A refresh waits for the current mixer snapshot before returning.
- The `sq7.unmute_channel_by_name` action resolves an exact, case-insensitive input-channel label and sends an absolute MIDI unmute command.
- A missing or duplicate label, failed refresh, or offline console stops the action without sending the unmute command.

## Install

Copy `custom_components/sq7` into Home Assistant's `custom_components` directory, restart Home Assistant, then add **Allen & Heath SQ7** under Settings → Devices & services. Enter the console's IP/hostname and MIDI channel.

## Network access

Allow Home Assistant to connect to:

- TCP 51326 for reading current channel names through the SQ's live control protocol.
- TCP 51325 for MIDI-over-TCP mute control.
- The SQ control handshake also negotiates an ephemeral UDP meter port; permit the mixer to send UDP to Home Assistant on that port.

Channel-name discovery uses a community reverse-engineered protocol. The MIDI mute command follows Allen & Heath's published SQ MIDI protocol. This project is independent and is not affiliated with Allen & Heath.

## Automation order

Call `button.press` on the integration's **Refresh channels** button, then call `sq7.unmute_channel_by_name` targeting the integration device and providing the channel's label.

The unmute action uses the latest successful snapshot; if it is older than 30 seconds, it refreshes automatically. Names are trimmed and compared case-insensitively. Duplicate matches are treated as ambiguous and fail safely.

## Protocol attribution

The live SQ protocol implementation is based on public interoperability research, including the MIT-licensed [allen-heath-sq-tools](https://github.com/hrueger/allen-heath-sq-tools) project.
