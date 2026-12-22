# Making a release

1. Change the version in `src/autocue/__init__.py`, and in `pi/release.json` the multicam it was tried with and what's new. Commit.
2. `python tools/release/check.py` looks for anything private in every commit that would become public. Put your own private words
   (name, Wi-Fi) in `.piprompter-release/private-words.txt` in your user folder first, one a line.
3. Push the commit, then its tag: `git tag v1.1.0`, `git push github v1.1.0`.
4. GitHub packs the program and **waits**. It sends the owner an email. The run's page shows the version, the multicam and the notes:
   press *Review deployments*, tick *release*, *Approve*. Only then is it signed and published. Prompters see it within six hours.

Approve only a version you asked for just now. If one is waiting that you didn't, press *Reject* and read "If somebody gets in" below.
A published version is never replaced: a mistake is put right with a new version. When only multicam has changed, raise the last number.
In the repository's Settings, Releases, *Enable release immutability* has GitHub enforce that too.

## What is signed

`pi-release.json`, byte for byte, by `ssh-keygen -Y sign` with an Ed25519 key, namespace `pi-release@sleeypyshoes.github.io`. The
signature is `pi-release.json.sig`. The file names both programs, each with its version, address, size and SHA-256, so the one
signature covers both downloads:

    {"format": 1, "number": 1797915600, "notes": "...", "needs": {"python": "3.13", "machine": "aarch64"}, "apps": {
      "piprompter": {"version": "1.1.0", "file": "piprompter-v1.1.0.tar.gz", "url": "https://github.com/sleeypyshoes/PiPrompter/releases/download/v1.1.0/piprompter-v1.1.0.tar.gz", "size": 1, "sha256": "..."},
      "multicam": {"version": "0.15.0", "file": "multicam-viewer-v0.15.0.zip", "url": "https://github.com/sleeypyshoes/multicam/releases/download/v0.15.0/multicam-viewer-v0.15.0.zip", "size": 1, "sha256": "..."}}}

`number` goes up with every one signed, so an old one can't be sent again. multicam's zip is fetched by the signing job from multicam's
own release and compared with the `.sha256` beside it.

## The key

It is the secret `SIGNING_KEY` of the environment `release`: only version tags can use that, and only after the owner has approved.
GitHub never shows a secret again, so the one other copy is in the owner's password manager. `Update key.bat` does all of this. Its public
half is a line in `src/autocue/update_keys`; a signature is tried against the keys inside the version being released, so a version
can't go out that would refuse the next one.

- **The secret has gone from GitHub, the copy is there:** `Update key.bat`, choose 2.
- **Changing it, planned:** `Update key.bat`, choose 1: it makes the next key and leaves GitHub's alone. Add its line *under* the old one
  in `update_keys` and release that, signed with the old key. Once every prompter has it, choose 2 to put the new key on GitHub. Take the
  old line out in a later release.
- **Both copies lost:** prompters go on working but take no more updates. Make a new key, and put its line in
  `~/apps/piprompter/current/src/autocue/update_keys` by hand on each prompter.
- **If somebody gets in** (to the GitHub account, or the key): on GitHub change the password, sign out all other sessions, take away
  tokens and SSH keys you don't know, and make sure two-factor sign-in is on. Delete the `release` environment, which removes the secret.
  Delete any release that isn't yours: prompters only see the latest. Then make a new key and put it on every prompter **by hand**, taking
  the old line out: an update signed with the old key can't be trusted to do it, because the thief can sign one too.
