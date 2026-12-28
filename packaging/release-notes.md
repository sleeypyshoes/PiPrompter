## What's new in 0.41.0

**Clips coming in can be stopped, cleared or deleted**, on the remote and in the prompter's menu, under Footage. Each asks first.

- **Stop** a clip that is still arriving, or choose **Don't copy** for one on a card. It stays in the list as "Not kept", where you can let it in after all, and the prompter doesn't call everything safe while it is there. One stopped over Wi-Fi is forgotten after a week. The card and the camera aren't changed.
- **Clear** one that was cut off.
- **Delete** one that is copied. It goes in the recycle bin, where you can restore it. The next Studio, after 0.27.0, shows it there by name.

**Moving a clip to a new session of its own now asks first**, and a clip that is already on the machine says Filing, not Arriving.

**For the next Studio:** each script says how many words it has, Studio can copy a script or put it in another project, and a project's folder is found inside folders of your own.

Tried with automatic tests and made-up clips. Not tried yet with a real camera sending over Wi-Fi.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.41.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.41.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.41.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
