## What's new in 0.27.0

**Your projects from Studio, on the prompter** (with GORILLAGEAR Studio 0.16.0 or newer)
- The projects you make in Studio are on the prompter and its remote too, with their parts in order.
- Press **Film this** in Studio for a part with no script, and the prompter opens in that project, ready to add one: write it there, import it from Google Drive, or choose one you have. The same script can be on more than one part.
- Add a project or a part, film a part and finish filming from the prompter itself, with only the controller. They show in Studio as well.
- **Film this** and **Film more** always start a new recording. Before, opening the same script again carried on the last one, so a second day's takes went in with the first day's.
- The prompter says which part you are filming, and each recording keeps that with it, so Studio puts it in the right place.

On its own, PiPrompter works as it did in 0.26.0.

**Installing**

PiPrompter opens as a normal app on Windows and on a Mac. No Python needed. It comes with a small British English speech model, so it follows your voice without the internet.

**Windows:** download **PiPrompter-Setup-0.27.0.exe** and run it. No admin rights needed. Windows may say *"Windows protected your PC"*, because it isn't code-signed: click **More info**, then **Run anyway**.

**Mac** (macOS 11 or newer): open **PiPrompter-0.27.0-mac-apple.dmg** (M1 and newer) or **PiPrompter-0.27.0-mac-intel.dmg**, and drag PiPrompter onto Applications. It isn't signed by Apple: the first time, press **Done**, then **Open Anyway** in System Settings > Privacy & Security. Say yes when it asks for the microphone.

It opens in a Google Chrome or Microsoft Edge window, so it needs one of them. Your settings, scripts and recordings are in a folder called PiPrompter in your own folder, and removing the app leaves them there. It doesn't update itself yet: install the new version over the old one.

It is tested on GitHub's Windows and Mac machines: it installs, opens and loads its speech model. It has not been tried there with a real microphone or camera.

Built on [autocue](https://github.com/EdNutting/autocue) by Ed Nutting, under the MIT licence. **ffmpeg-source.tar.gz** is the source of the FFmpeg inside the app: you don't need it to use PiPrompter.
