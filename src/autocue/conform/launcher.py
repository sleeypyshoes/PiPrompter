"""
What an editor double-clicks in a session folder they have just
downloaded. The timelines name their media by where it lay when they
were written (on the prompter): the launcher finds each file in the
folder as it lies now and writes that in, so the editing program is
never left asking where the media is. Then it opens the project and
shows the one file to import.

Windows first (a .bat holding PowerShell, which every Windows has).
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote, unquote
from xml.sax.saxutils import escape, unescape

from .cameras import pick

# The start of each launcher: it finds every media file in the folder and
# points the timelines at them. @APP@ is the program it is for.
_POINT = r'''@echo off
rem Autocue: sets this folder up for Adobe @APP@. Double-click it.
set "AUTOCUE_SELF=%~f0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$t = [IO.File]::ReadAllText($env:AUTOCUE_SELF); iex $t.Substring($t.LastIndexOf('#POWERSHELL#') + 12)"
echo.
pause
exit /b
#POWERSHELL#
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $env:AUTOCUE_SELF
Write-Host ''
Write-Host 'Autocue: setting up this folder for @APP@'
Write-Host ('  ' + $root)
Write-Host ''

# Every clip and sound file here, by its name. The copies in Session are the prompter's
# working files: one anywhere else is preferred.
$media = @{}
$found = Get-ChildItem -LiteralPath $root -Recurse -File | Where-Object { $_.Extension -match '^\.(mp4|mov|mxf|wav)$' }
foreach ($f in ($found | Sort-Object { $_.FullName -match '[\\/]Session[\\/]' })) {
    if (-not $media.ContainsKey($f.Name)) { $media[$f.Name] = New-Object System.Collections.ArrayList }
    [void]$media[$f.Name].Add($f.FullName)
}
function Parts([string]$path) { return @((Split-Path -Parent $path).Substring($root.Length) -split '[\\/]' | Where-Object { $_ -ne '' }) }
# Whether two files are copies of one: as long as each other, and alike at the start, in the middle and at the end
function Same([string]$a, [string]$b) {
    $size = (Get-Item -LiteralPath $a).Length
    if ($size -ne (Get-Item -LiteralPath $b).Length) { return $false }
    $one = [IO.File]::OpenRead($a); $two = [IO.File]::OpenRead($b)
    try {
        $x = New-Object byte[] 65536; $y = New-Object byte[] 65536
        foreach ($at in @(0, [Math]::Max(0, [Math]::Floor($size / 2) - 32768), [Math]::Max(0, $size - 65536))) {
            [void]$one.Seek($at, 'Begin'); [void]$two.Seek($at, 'Begin')
            $n = $one.Read($x, 0, 65536); $m = $two.Read($y, 0, 65536)
            if ($n -ne $m -or [BitConverter]::ToString($x, 0, $n) -ne [BitConverter]::ToString($y, 0, $m)) { return $false }
        }
        return $true
    } finally { $one.Close(); $two.Close() }
}
# Two cameras can each have a C0001.MP4: the one meant lies in its own camera's folder. Where nothing
# tells two different files apart, both come back: which is meant is for you to say, not for this to guess.
function Pick([string]$folder, [bool]$proxy, $found) {
    $left = @()
    if ($folder) {
        $left = @($found | Where-Object { (Parts $_) -contains $folder })
        if (-not $left.Count) { $left = @($found | Where-Object { @(Parts $_ | Where-Object { $_.EndsWith('(' + $folder + ')') }).Count }) }
    }
    if (-not $left.Count) { $left = @($found | Where-Object { (Parts $_) -notcontains 'Session' }) }
    if (-not $left.Count) { $left = @($found) }
    $kind = @($left | Where-Object { ((Parts $_) -contains 'Proxy') -eq $proxy })
    if ($kind.Count) { $left = $kind }
    foreach ($other in ($left | Select-Object -Skip 1)) { if (-not (Same $left[0] $other)) { return $left } }
    return $left[0]
}

function ToUrl([string]$path) {
    $parts = $path -replace '\\', '/' -split '/' | Where-Object { $_ -ne '' } | ForEach-Object { [uri]::EscapeDataString($_) }
    return 'file://localhost/' + ($parts -join '/')
}
function XmlText([string]$text) { return $text.Replace('&', '&amp;').Replace('<', '&lt;').Replace('>', '&gt;') }
function PlainText([string]$text) { return $text.Replace('&lt;', '<').Replace('&gt;', '>').Replace('&quot;', '"').Replace('&apos;', "'").Replace('&amp;', '&') }

$script:missing = @{}
$script:unsure = @{}
$changed = 0
$utf8 = New-Object System.Text.UTF8Encoding($false)
foreach ($xml in (Get-ChildItem -LiteralPath $root -Recurse -File -Filter *.xml)) {
    $text = [IO.File]::ReadAllText($xml.FullName)
    if ($text -notmatch '<xmeml') { continue }
    $new = [regex]::Replace($text, '<pathurl>([^<]*)</pathurl>', [System.Text.RegularExpressions.MatchEvaluator] {
        param($m)
        $all = @((PlainText $m.Groups[1].Value) -split '/' | ForEach-Object { [uri]::UnescapeDataString($_) })
        $was = @($all | Where-Object { $_ -ne 'Proxy' })
        $name = $was[-1]
        $folder = if ($was.Count -gt 1) { $was[-2] } else { '' }
        if ($media.ContainsKey($name)) {
            $these = @(Pick $folder ($all -contains 'Proxy') $media[$name])
            if ($these.Count -eq 1) { return '<pathurl>' + (XmlText (ToUrl $these[0])) + '</pathurl>' }
            $script:unsure[$name] = $these
            return $m.Value
        }
        $script:missing[$name] = $true
        return $m.Value
    })
    if ($new -ne $text) { [IO.File]::WriteAllText($xml.FullName, $new, $utf8); $changed++ }
}
Write-Host ("Media found here: {0} files. Timelines pointed at them: {1}." -f @($found).Count, $changed)
if ($script:missing.Count) {
    Write-Host ''
    Write-Host 'NOT FOUND in this folder (still downloading, or not sent):' -ForegroundColor Yellow
    $script:missing.Keys | Sort-Object | ForEach-Object { Write-Host ('  ' + $_) -ForegroundColor Yellow }
    Write-Host 'Run this again once they are here.' -ForegroundColor Yellow
}
if ($script:unsure.Count) {
    Write-Host ''
    Write-Host 'MORE THAN ONE FILE of the same name, and nothing says which is meant. None was chosen:' -ForegroundColor Yellow
    foreach ($name in ($script:unsure.Keys | Sort-Object)) {
        Write-Host ('  ' + $name) -ForegroundColor Yellow
        $script:unsure[$name] | ForEach-Object { Write-Host ('      ' + $_.Substring($root.Length + 1)) -ForegroundColor Yellow }
    }
    Write-Host 'In the editing program, find these yourself: it asks where they are.' -ForegroundColor Yellow
}
'''

PREMIERE_BAT = _POINT.replace("@APP@", "Premiere Pro") + r'''
$import = Get-ChildItem -LiteralPath $root -Recurse -File -Filter '* - Premiere.xml' | Select-Object -First 1
if (-not $import) {
    # AnySync's, in a shoot folder the two share ("Intro synced.xml"); "... - Synced.xml" is one of the prompter's own parts
    $import = Get-ChildItem -LiteralPath $root -Recurse -File -Filter '* synced.xml' | Where-Object { $_.Name -notlike '* - Synced.xml' } | Select-Object -First 1
}
$project = Get-ChildItem -LiteralPath $root -Recurse -File -Filter *.prproj | Where-Object { $_.FullName -notmatch 'Auto-Save' } | Select-Object -First 1
if (-not $project) {
    # Filmed for a part of a project: AnySync keeps its cut in the project's Premiere folder, and says its name here.
    # Only the part's own name is gone by ("1 Intro", "1 Intro take 2"), so that a note from elsewhere opens nothing.
    $note = Join-Path $root 'Misc\AnySync\cut.json'
    if (Test-Path -LiteralPath $note) {
        $name = ''
        try { $name = [string](Get-Content -LiteralPath $note -Raw -Encoding UTF8 | ConvertFrom-Json).name } catch { }
        $part = Split-Path -Parent $root
        $own = Split-Path -Leaf $part
        $take = if ($name.Length -gt $own.Length + 6 -and $name.StartsWith($own + ' take ')) { $name.Substring($own.Length + 6) } else { '' }
        if ($name -ceq $own -or $take -match '^[0-9]{1,3}$') {
            # The parts' folders are at the top of the project's folder, or in its Recordings folder
            $whole = Split-Path -Parent $part
            if ((Split-Path -Leaf $whole) -ceq 'Recordings' -and -not (Test-Path -LiteralPath (Join-Path $whole 'project.json'))) { $whole = Split-Path -Parent $whole }
            $cut = Join-Path (Join-Path $whole 'Premiere') ($name + '.prproj')
            if (Test-Path -LiteralPath $cut -PathType Leaf) { $project = Get-Item -LiteralPath $cut }
        }
    }
}
Write-Host ''
if ($project) {
    Write-Host ('Opening the project: ' + $project.Name)
    Start-Process -FilePath $project.FullName
} else {
    Write-Host 'No Premiere project in this folder: open Premiere and make a new one, saved here.'
}
if ($import) {
    Start-Process explorer.exe -ArgumentList ('/select,"' + $import.FullName + '"')
    Write-Host ''
    Write-Host 'Last step, in Premiere: File, Import (Ctrl+I) and choose'
    Write-Host ('  ' + $import.Name) -ForegroundColor Cyan
    Write-Host 'or drag it from the window that has just opened into the Project panel.'
    Write-Host 'It brings in the footage, the sound and the timelines, in their own bins.'
}
'''

# A voiceover (audio mode): the Cutdown opened in the newest Audition there is
AUDITION_BAT = _POINT.replace("@APP@", "Audition") + r'''
$cut = Get-ChildItem -LiteralPath $root -Recurse -File -Filter '* - Audition.xml' | Select-Object -First 1
$programs = if ($env:AUTOCUE_PROGRAMS) { $env:AUTOCUE_PROGRAMS } else { $env:ProgramFiles }    # the tests' stand-in, if any
$app = Get-ChildItem -LiteralPath (Join-Path $programs 'Adobe') -Directory -Filter 'Adobe Audition*' -ErrorAction SilentlyContinue |
    Sort-Object Name -Descending | ForEach-Object { Join-Path $_.FullName 'Adobe Audition.exe' } |
    Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
Write-Host ''
if (-not $cut) {
    Write-Host 'No "... - Audition.xml" in this folder: is the download finished?' -ForegroundColor Yellow
} elseif ($app) {
    Write-Host ('Opening in ' + (Split-Path -Leaf (Split-Path -Parent $app)) + ': ' + $cut.Name)
    Start-Process -FilePath $app -ArgumentList ('"' + $cut.FullName + '"')
    Write-Host ''
    Write-Host 'If Audition opens with nothing in it: File, Open (Ctrl+O) and choose'
    Write-Host ('  ' + $cut.Name) -ForegroundColor Cyan
} else {
    Start-Process explorer.exe -ArgumentList ('/select,"' + $cut.FullName + '"')
    Write-Host 'Audition was not found in Program Files. Open it, then File, Open and choose'
    Write-Host ('  ' + $cut.Name) -ForegroundColor Cyan
}
Write-Host ''
Write-Host 'Each clip says which sound it is: 1 Original, 2 Cleaned or 3 Enhanced. One track is switched on.'
Write-Host '"... - Takes.xml" opens every run whole, with a marker on each take.'
'''


def to_import(root: Path) -> Path | None:
    """The timeline for Premiere in a session's folder, as the launcher picks it: the prompter's own first, else AnySync's."""
    own = next(iter(sorted(root.rglob("* - Premiere.xml"))), None)
    return own or next((p for p in sorted(root.rglob("*.xml")) if p.name.lower().endswith(" synced.xml")
                        and not p.name.lower().endswith(" - synced.xml")), None)


MEDIA = (".mp4", ".mov", ".mxf", ".wav")


def url(path: Path) -> str:
    """A file as the editing programs name it."""
    return "file://localhost/" + "/".join(quote(part, safe="") for part in str(path).replace(chr(92), "/").split("/") if part)


def point(root: Path) -> tuple[int, set[str], dict[str, list[str]]]:
    """
    What the launcher does, done from Python (after a fetch over the
    network): every timeline in the folder names its media where it now
    lies. Returns how many timelines were changed, the names of any
    files they want that are not in the folder, and any there are two
    different ones of with nothing to say which is meant ({name: where
    they are}): those are left as they were.
    """
    root = Path(root)
    media: dict[str, list[tuple[str, Path]]] = {}
    found = [p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in MEDIA]
    for path in sorted(found, key=lambda p: ("Session" in p.relative_to(root).parts, str(p))):
        # The copies in Session are working files: one anywhere else first
        media.setdefault(path.name, []).append((path.parent.relative_to(root).as_posix(), path))
    changed, missing = 0, set()
    unsure: dict[str, list[str]] = {}

    def swap(match: re.Match[str]) -> str:
        *above, name = [unquote(part) for part in unescape(match.group(1)).split("/")]
        if name in media:
            # Two cameras can each have a C0001.MP4: the one meant is in its own camera's folder
            folder = next((part for part in reversed(above) if part != "Proxy"), "")
            these = pick(folder, media[name], "Proxy" in above)
            if len(these) == 1:
                return "<pathurl>" + escape(url(these[0].resolve())) + "</pathurl>"
            unsure[name] = [path.relative_to(root).as_posix() for path in these]
            return match.group(0)
        missing.add(name)
        return match.group(0)
    for xml in root.rglob("*.xml"):
        try:
            text = xml.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if "<xmeml" not in text:
            continue
        new = re.sub(r"<pathurl>([^<]*)</pathurl>", swap, text)
        if new != text:
            xml.write_text(new, encoding="utf-8", newline="")
            changed += 1
    return changed, missing, unsure


def write(root: Path, audition: bool = False) -> list[Path]:
    """Put the launcher in a session folder (Premiere's, or Audition's for a voiceover). Returns what was written."""
    target = Path(root) / ("Open in Audition (Windows).bat" if audition else "Open in Premiere (Windows).bat")
    text = AUDITION_BAT if audition else PREMIERE_BAT
    # A .bat is read by Windows in its own line endings
    target.write_bytes(text.replace("\r\n", "\n").replace("\n", "\r\n").encode("ascii"))
    return [target]
