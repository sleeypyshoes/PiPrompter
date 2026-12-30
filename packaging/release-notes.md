## What's new in 0.50.0

**Copying footage goes on by itself.** If a camera or its card is pulled out in the middle, that recording and the ones after it carry on when it's plugged back in. Copying no longer waits for an edit to finish: the two run side by side.

**It says when a camera's clips are missing.** A recording said "all checked" even if another camera that filmed it had no clips here yet. It now names that camera, and says to keep every card as it is. It goes by camera, so it can't tell if one clip of several is missing.

**Listen, always in view.** A button beside the sound level on the remote plays the microphone in the headphones of the device in front of you. It changes nothing in the recording, and stops by itself if it starts to howl.

**Only a voice counts as a working microphone.** Hiss from an empty adapter stays "Waiting for a mic", and an input turned right down says "Level at zero" or "Muted".

**Follow reader works on a wide screen**, with the cameras beside the script. **Alt+Enter** is full screen. The camera view is the right way up on a flipped glass.

**Lighter on a Pi:** it no longer reads every past recording again and again to look for new clips.

**Fixed:** switching clips over Wi-Fi off and on quickly could cut off a clip being sent.

Tried with automatic tests, not yet with real cameras, cards or microphones.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.50.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.50.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.50.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
