## What's new in 0.29.0

**Every setting has one place**
- Settings on the prompter and on the remote are now sorted under the same names: This machine, Wi-Fi and devices, Storage, After filming, Accounts and AI, Prompter, Sound, and Cameras and lights. Nothing has been taken away, and what you have set stays.
- **On the prompter:** the menu over the script is short now, with what you need while reading, such as pause, edit the text, lines to read again and text size. **All settings** opens everything else.
- **Google Drive, Claude and the online services** are together, under Accounts and AI.
- **In GORILLAGEAR Studio 0.18.0 or newer**, the remote's settings are in Studio's own Settings, with everything else. Beside the script there is only a small box, **While you film**. In an older Studio, or without Studio, they stay in the remote.

**Choosing a script for a part**
- Scripts are in a folder for each project, instead of one long list. The Archive comes last.
- A search looks in every folder at once, by name, by project and by the words in the script.

None of this has been tried yet on a Raspberry Pi, a real phone or with a controller.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.29.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.29.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.29.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
