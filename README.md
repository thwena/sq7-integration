# SQ7 Home Assistant Integration

> **Development status: Not currently working.** Channel refresh is still failing in testing. This integration is not ready for use until the SQ7 connection and channel-name refresh are confirmed to work.

A Home Assistant integration for an Allen & Heath SQ7. It reads live input-channel names from the mixer, provides a **Refresh channels** button, and exposes a name-based unmute action.

## Features

- Connects directly to the SQ; Mixing Station is not required.
- The supplied Mixing Station capture shows a successful control connection and channel-state snapshot, but no separate cleartext username/PIN request. This integration does not implement Mixing Station's app-side login or SQ user-role restrictions. Do not rely on SQ user roles to restrict this integration; limit network access to trusted devices.
- Loads channel labels when connecting and reconnects automatically after the console/network drops.
- A button and service explicitly refresh the channel list. A refresh waits for the current mixer snapshot before returning.
- The `sq7.list_channels` action refreshes the mixer and returns input numbers and labels.
- The `sq7.mute_channel_by_name` and `sq7.unmute_channel_by_name` actions resolve an exact, case-insensitive input-channel label and send an absolute MIDI mute command. Name discovery currently covers the 48 mono inputs.
- Number-based mute and unmute actions let an automation target a channel type and one-based number directly. Supported types are inputs, groups, FX returns, LR, auxes, FX sends, matrices, DCAs, and mute groups.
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

In Home Assistant, open **Settings → Automations & scenes**, create or edit an automation, and choose **Add action**. Search for **SQ7: Mute channel by name** or **SQ7: Unmute channel by name**, then select the mixer and enter the channel label. Those actions are available in the automation editor; Developer Tools → Actions is only for manually testing them.

To target a fixed strip instead, choose **SQ7: Mute channel by number** or **SQ7: Unmute channel by number**, then select the channel type and enter its number. The number is one-based within that type; for example, DCA 2 is type **DCA**, number **2**. The available direct-number types follow the SQ MIDI mute table.

For an unmute sequence, add `button.press` for the integration's **Refresh channels** button before the **SQ7: Unmute channel by name** action. The unmute action also refreshes automatically when its cached channel list is older than 30 seconds.

To inspect names, run **SQ7: List channels** in Developer Tools → Actions and choose the SQ7 device. It refreshes the full parameter snapshot and returns recognized named slots plus raw B3 addresses for other named slots. The parser marks uncertain slot mappings instead of silently treating them as a known type.

The action can also be added directly in automation YAML:

```yaml
action: sq7.unmute_channel_by_name
data:
  device_id: YOUR_SQ7_DEVICE_ID
  channel_name: Pastor Mic
```

```yaml
action: sq7.mute_channel_by_number
data:
  device_id: YOUR_SQ7_DEVICE_ID
  channel_type: dca
  channel_number: 2
```

The unmute action uses the latest successful snapshot; if it is older than 30 seconds, it refreshes automatically. Names are trimmed and compared case-insensitively. Duplicate matches are treated as ambiguous and fail safely.

## Protocol attribution

The live SQ protocol implementation is based on public interoperability research, including the MIT-licensed [allen-heath-sq-tools](https://github.com/hrueger/allen-heath-sq-tools) project. The connection startup sequence was compared with a successful Mixing Station capture on an SQ7. For parameter subscription, the integration generates the documented 8 KiB all-parameters mask in code; users do not need to provide a capture or binary file.
