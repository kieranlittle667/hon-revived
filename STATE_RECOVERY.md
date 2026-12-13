# Fork changes

This fork tracks [mmalolepszy/hon-revived](https://github.com/mmalolepszy/hon-revived) and adds a few changes that keep appliance states current when the hOn push feed misses an update.

## What's different

- Every five minutes, each appliance is refreshed from the hOn API, whether or not push updates have arrived. Each refresh is limited to 30 seconds, and one failing appliance doesn't stop the others.
- An appliance whose refresh fails is shown as unavailable in Home Assistant until a later refresh succeeds.
- If hOn can't be reached when Home Assistant starts (for example a DNS or connection failure), setup is retried automatically instead of failing.
- Unloading or reloading the integration closes the hOn connection.
- The integration uses the matching fork of the library, [kieranlittle667/pyhon-revived](https://github.com/kieranlittle667/pyhon-revived), pinned to a specific commit in `manifest.json`.

## Requirements

Home Assistant 2026.12.0 or later.

## Known limitations

- A command being accepted by hOn doesn't mean the appliance has started. Check the appliance's reported state.
- Upstream's two-zone wine cellar changes reorganise zone entities, so dashboards and automations using them may need updating.
