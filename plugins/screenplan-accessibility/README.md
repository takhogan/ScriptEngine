# screenplan-accessibility

A ScreenPlan plugin action, `accessibilityLocate`. It finds an element in the
device's accessibility tree by its text, id, description or class, and answers
it **as a detectObject match**. A mouse action whose input expression is the
output variable then clicks inside the element, as it would on a detect's
match. ScriptEngine's `docs/plugins.md` explains plugin actions.

| device | tree | install |
|---|---|---|
| an Android phone over adb (`phone0=adb:<serial>`) | uiautomator2 (`dump_hierarchy`) | `pip install "./plugins/screenplan-accessibility[android]"` |
| this Windows machine's screen (`host`, a `python` device) | UI Automation through pywinauto | `pip install "./plugins/screenplan-accessibility[windows]"` |

Neither package is published yet. Then allow it with
`screenplan run … --allow-plugin accessibilityLocate`, or on a controller by
adding `"accessibilityLocate"` to `allowedPlugins`.

uiautomator2 reaches the phone through the adb server the engine already uses
(127.0.0.1:5037). It runs a small server APK on the phone, `u2.apk`, which the
plugin puts there the first time, before uiautomator2 connects: a few seconds.
The plugin writes the file itself and checks it on the phone by size and MD5,
because uiautomator2 3.17's own push (through adbutils 2.12's sync push, which
writes with `send` under uiautomator2's time limit) can lose bytes. That left
a fresh phone with `failed to push u2.apk ... set U2_APK_PATH`. `U2_APK_PATH`
still moves the file, for both.

## Tree first, then pixels

When no element matches, the action fails the way a detect that found
nothing does. So give it a pixel detect as its firstMatch sibling:

```
accessibilityLocate (text "Connected devices")  ─┐
detectObject (a template of the same row)       ─┴─> mouseInteractionAction (input: the match)
```

Both answer the same output variable. The tree is tried first, and the
template only when the tree has no such element: an app that draws its own UI,
a game, a remote desktop. A device with no tree (a PiKVM, a sim pack, a Mac) is
an error by default. Set `onUnavailable: fail` to make it a miss instead, so
the detect runs.

## The query

All the keys given must match. An empty key, or `any` for a flag, is ignored.

| key | Android | Windows |
|---|---|---|
| `text`, `textContains` (case ignored), `textMatches` (regex) | text | Name |
| `id` | resource-id: `com.app:id/login`, or just `login` | AutomationId |
| `description`, `descriptionContains` | content-desc (an icon's label) | HelpText |
| `className` | `android.widget.Button`, or just `Button` | ControlType: `Button`, `Edit`… |
| `package` | `com.android.settings` | the program: `notepad.exe` |
| `window` | | part of the top-level window's title. It also makes the walk faster. |
| `clickable`, `enabled`, `checked`, `selected`, `focused` | the node's flags | `enabled`; `clickable` means an invokable control type |

`text`, `textContains`, `id`, `description` and `window` are templates
(`{variable}`). Only visible elements with a size on the screen match.

- `index` picks among several matches, in the tree's order (0 is the first).
- `timeoutSeconds` reads the tree again until an element matches, or the time runs out.
- `elementVarName` stores the element itself: its text, id, class, bounds and flags.
- The action's result file records the query, how many nodes and matches there were, the element, and its box.

The element's bounds are scaled from the tree's coordinates to a screenshot
taken just after the tree is read. That covers an Android screenshot at
another size, and Windows display scaling.

`SCREENPLAN_ACCESSIBILITY_TREE=<file>` stands in for the device's tree. The
file is a uiautomator XML dump (`adb shell uiautomator dump`) or this
package's JSON. Use it to write a query against a saved dump, or for tests.

## Example

`examples/TapByText` needs an Android phone on its Settings app. It taps
"Connected devices" and waits for "Pair new device". Both are inputs, so
change them for another phone or language:

```bash
screenplan run plugins/screenplan-accessibility/examples/TapByText \
  --device phone0=adb:<serial> --allow-plugin accessibilityLocate
```

A pass is `status: passed`, with `found: true` and `tapped` holding the
element that was tapped.

## Licence

Apache-2.0. Its dependencies, all optional:

- `[android]`: uiautomator2 (MIT), which brings adbutils (MIT), requests (Apache-2.0), lxml (BSD-3-Clause), Pillow (MIT-CMU), retry2 (Apache-2.0) and others, all permissive.
- `[windows]`: pywinauto (BSD-3-Clause), with comtypes (MIT), pywin32 (PSF-2.0) and six (MIT). It is installed only on Windows, so pywinauto's Linux dependency python-xlib (LGPL) never comes in.
