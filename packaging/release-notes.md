## What's new in 0.25.0

**Copy your footage on Windows and Mac too**
- Plug a camera or its card into the computer and PiPrompter finds it, as it does on a Raspberry Pi. Clips from your sessions are copied by themselves if After filming is set to Automatic.
- Clips filmed without the prompter are listed by the day they were shot, however old. Press **Copy** and they become a shoot of their own. On a computer they are only copied when you ask.
- PiPrompter only reads the card. It never changes or deletes anything on it.
- It is tested with made-up cards on GitHub's Windows and Mac machines. It hasn't been tried with a real camera or card reader on a PC or Mac yet, so check your clips are there before you wipe a card.

**The prompter on your TV**
- Show the script, the cameras or both on a TV over Wi-Fi: open /tv at the prompter's address in the TV's browser, and work it with the TV's remote. It hasn't been tried on a real TV yet.

**Also**
- Your sessions show in GORILLAGEAR Studio by themselves. You no longer have to add the folder there.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.25.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.25.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.25.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
