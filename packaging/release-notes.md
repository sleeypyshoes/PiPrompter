## What's new in 0.44.0

**Record, then Start.** Record on a part in GORILLAGEAR Studio's Projects page opens the prompter with that part's script up and one **Start** button. A part with no script offers to add one, or to start without.

**A tidier remote.** It has its own right-click menu, and a double click renames a script or part. **Quick record** is there when nothing is open. A new script opens ready to type, **New** holds New script and Import from Google Drive, and the project chooser says Change.

**Playing a recording can start anywhere in it.** Studio 0.31.0 uses this for its small player with a waveform.

**Google Drive in Settings says where the client ID and secret come from**, step by step, with links to Google's own pages.

Tried with automatic tests. Not tried yet on a real Raspberry Pi or phone, or with a real Google sign-in.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.44.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.44.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.44.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
