# Tweak catalog

Every tweak OpenTweaks ships, generated from `opentweaks/catalog/` by `tools/catalog_doc.py`.
**Risk** is how likely it is to cause a problem. **Evidence** is how well its effect is documented or measured: `proven`, `situational` (helps on some PCs) or `weak` (popular, rarely measurable).


## Gaming

| Tweak | Risk | Impact | Evidence | Restart | In presets |
|---|---|---|---|---|---|
| **Game Mode on**<br>Turns on Windows Game Mode, which holds back Windows Update installs and driver installs and gives the game priority while it runs. | low | low | proven | – | yes |
| **Background recording off**<br>Turns off Windows' game capture (Xbox Game Bar / Game DVR), including background recording, which keeps encoding the last few minutes of gameplay. | low | medium | proven | – | yes |
| **Hardware-accelerated GPU scheduling**<br>Lets the graphics card manage its own memory and work queue instead of the CPU doing it. | low | low | situational | restart | yes |
| **Optimizations for windowed games**<br>Switches older DirectX 10/11 games running windowed or borderless to the flip presentation model, which lowers latency and allows VRR. | low | medium | proven | – | yes |
| **Fullscreen optimizations off (global)**<br>Makes exclusive-fullscreen games use real exclusive fullscreen instead of Windows' optimized borderless mode. | medium | low | weak | – | no |
| **MMCSS 'Games' task priority**<br>Raises the CPU, GPU and disk priority Windows gives to threads registered with the multimedia scheduler under the 'Games' task. | low | low | weak | – | yes |
| **Less CPU reserved for background tasks**<br>Lowers the share of CPU the multimedia scheduler keeps for low-priority work from 20% to 10% (the lowest value Windows accepts). | low | low | situational | – | yes |
| **Foreground CPU time slices (0x26)**<br>Sets Win32PrioritySeparation to 0x26: short, fixed CPU time slices with a 3x boost for the window in front. | low | low | weak | – | yes |
| **Global timer resolution requests**<br>Since Windows 10 2004, a program's timer-resolution request only affects that program. This brings back the old behaviour, where one request (like the Timer tool) applies to the whole system. | medium | low | situational | restart | not on laptops |

## Power

| Tweak | Risk | Impact | Evidence | Restart | In presets |
|---|---|---|---|---|---|
| **High performance power plan**<br>Switches to the High performance plan, which keeps the CPU from dropping to its lowest clock speeds. | low | medium | proven | – | not on laptops |
| **Ultimate Performance power plan**<br>Creates and switches to the hidden Ultimate Performance plan, which also turns off most power-saving timers. | medium | low | situational | – | no |
| **Power throttling off**<br>Stops Windows from running background processes in low-power (EcoQoS) mode. | medium | low | situational | – | not on laptops |

## Input

| Tweak | Risk | Impact | Evidence | Restart | In presets |
|---|---|---|---|---|---|
| **Enhance pointer precision off**<br>Turns off Windows mouse acceleration, so the cursor moves the same distance for the same hand movement no matter how fast you move. | low | medium | proven | sign out | yes |
| **Sticky Keys shortcut off**<br>Stops the Sticky Keys, Filter Keys and Toggle Keys popups that appear when you hold or tap Shift, and that pull you out of a game. | low | none | proven | sign out | yes |

## Network

| Tweak | Risk | Impact | Evidence | Restart | In presets |
|---|---|---|---|---|---|
| **Network throttling off**<br>Stops Windows from limiting non-multimedia network traffic while audio or video is playing. | low | low | situational | – | yes |
| **Nagle's algorithm off (every adapter)**<br>Sends small TCP packets right away instead of grouping them, on every network adapter. | low | low | weak | restart | yes |
| **Stop sharing updates with other PCs**<br>Stops Windows from uploading updates to other computers in the background (Delivery Optimization peer-to-peer). | low | low | proven | – | yes |

## Background

| Tweak | Risk | Impact | Evidence | Restart | In presets |
|---|---|---|---|---|---|
| **Store apps can't run in the background**<br>Stops Microsoft Store apps from running when you are not using them. | medium | low | situational | – | yes |
| **Telemetry at minimum**<br>Sets diagnostic data to the lowest level your edition of Windows allows. | low | low | situational | – | yes |
| **Telemetry service off**<br>Disables the Connected User Experiences and Telemetry service (DiagTrack). | low | low | situational | restart | yes |
| **SysMain (Superfetch) off**<br>Disables SysMain, which preloads apps you use often into memory. | medium | low | situational | restart | yes |
| **Search indexing off**<br>Disables the Windows Search indexer service. | medium | low | situational | restart | no |
| **Edge stays closed when closed**<br>Stops Microsoft Edge from preloading at sign-in and from running in the background after you close it. | low | low | proven | – | yes |
| **Widgets off**<br>Turns off the Windows 11 Widgets board and its background process. | low | low | proven | – | yes |
| **Copilot sidebar off**<br>Turns off the built-in Windows Copilot sidebar. | low | none | situational | sign out | yes |
| **Tips, suggestions and auto-installed apps off**<br>Stops Windows from showing tips and suggested apps and from silently installing promoted apps. | low | none | proven | – | yes |
| **Web results in Start search off**<br>Start menu search only searches your PC, not Bing. | low | none | proven | sign out | yes |
| **No startup app delay**<br>Removes the delay Windows adds before starting your startup apps after sign-in. | low | none | proven | – | yes |

## Visual

| Tweak | Risk | Impact | Evidence | Restart | In presets |
|---|---|---|---|---|---|
| **Transparency effects off**<br>Turns off the see-through blur on the taskbar, Start menu and windows. | low | low | situational | – | yes |
| **Window and taskbar animations off**<br>Turns off the minimize/maximize animation, taskbar animations and Aero Peek. | low | none | proven | sign out | yes |
| **Shorter menu delay**<br>Lowers the delay before submenus open from 400 ms to 100 ms. | low | none | proven | sign out | yes |

## Security trade-offs

| Tweak | Risk | Impact | Evidence | Restart | In presets |
|---|---|---|---|---|---|
| **Memory Integrity (HVCI) off**<br>Turns off Core Isolation > Memory Integrity, which uses virtualization to check kernel code. Microsoft documents a performance cost in some games. | high | medium | proven | restart | no |
| **Virtualization-based security off**<br>Turns off virtualization-based security, the layer Memory Integrity and Credential Guard run on. | high | medium | proven | restart | no |
