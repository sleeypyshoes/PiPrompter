## What's new in 0.28.0

**A real folder for each project** (with GORILLAGEAR Studio 0.16.0 or newer)
- A recording filmed for a part of a Studio project is saved in that project's own folder, part by part: `Projects/Potato history/2 The famine/`. One filmed in the project with no part chosen goes in its `Unsorted` folder. Google Drive gets the same folders.
- A copy of the project's scripts is kept in its `Scripts` folder.
- Nothing you already have is moved, and a recording never moves after it is made.

**What is this footage for?**
- Clips on a card that were filmed without the prompter can be put in a part by hand. Choose **For** a part under **What is it for?**, for one clip or for everything filmed in one go, and it is copied into that part's folder. Nothing on the card is changed.
- When such clips turn up, the prompter opens Footage and asks, and the remote says where to choose.

**An Archive for older projects**
- The projects the prompter had before Studio's are put in an **Archive**, out of the main list, once. Any project can be put away or brought back: **More** on the prompter, or the project's page on the remote. Nothing in it is changed.

**A project on another computer**
- A project fetched to another computer arrives in the same folders, so Studio there shows each recording under the same part.

**A new logo** that looks like the prompter itself.

**Ready for Multicam's Auto switching**
- When a coming Multicam has Auto on, the prompter tells it when somebody is speaking and when nobody is, so it can change camera between sentences. No sound and no words are sent, and nothing at all when Auto is off.

On its own, PiPrompter works as it did in 0.27.0. None of this has been tried yet on a Raspberry Pi or with real cameras.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.28.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.28.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.28.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
