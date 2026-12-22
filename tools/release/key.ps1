# The key that signs updates. Run it by double-clicking "Update key.bat" (tools/release/README.md says when).
# It makes the key in a private temporary folder, helps you keep a copy in your password manager, puts it in the
# "release" environment on GitHub, and removes it from this PC. It sends the key to GitHub and nowhere else.
param([string]$Gh = 'gh', [string]$Repo = 'sleeypyshoes/PiPrompter', [string]$Leave = $PSScriptRoot)
$ErrorActionPreference = 'Stop'
$tool = Join-Path $env:SystemRoot 'System32\OpenSSH\ssh-keygen.exe'
$signer = 'releases@sleeypyshoes.github.io'
$space = 'pi-release@sleeypyshoes.github.io'
$mark = 'PIPROMPTER-UPDATE-KEY:'
$work = $null

function Say($text, $colour = 'Gray') { Write-Host $text -ForegroundColor $colour }
function Stop-Here($why) { throw [OperationCanceledException]::new($why) }
function Ask-Yes($question) { if ((Read-Host "$question Type yes to go on").Trim() -ne 'yes') { Stop-Here 'Stopped, as you asked.' } }

# Runs gh. What goes in goes by its input, never its arguments, so it is in no list of running programs.
function Invoke-Gh([string]$Arguments, [string]$In = '') {
    $p = New-Object Diagnostics.Process
    $p.StartInfo.FileName = $ghPath
    $p.StartInfo.Arguments = $Arguments
    $p.StartInfo.UseShellExecute = $false
    $p.StartInfo.RedirectStandardInput = $true
    $p.StartInfo.RedirectStandardOutput = $true
    $p.StartInfo.RedirectStandardError = $true
    [void]$p.Start()
    $err = $p.StandardError.ReadToEndAsync()
    $out = $p.StandardOutput.ReadToEndAsync()
    $bytes = (New-Object Text.UTF8Encoding $false).GetBytes($In)
    $p.StandardInput.BaseStream.Write($bytes, 0, $bytes.Length)
    $p.StandardInput.BaseStream.Close()
    $p.WaitForExit()
    [pscustomobject]@{ Ok = ($p.ExitCode -eq 0); Out = $out.Result.Trim(); Err = $err.Result.Trim() }
}
function Get-Gh([string]$Path) {
    $r = Invoke-Gh "api $Path"
    if (-not $r.Ok) { Stop-Here "GitHub didn't answer as expected: $($r.Err)" }
    $r.Out | ConvertFrom-Json
}

# On the clipboard, but kept out of Windows' clipboard history and of your other devices
function Set-PrivateClipboard([string]$Text) {
    Add-Type -AssemblyName System.Windows.Forms
    $d = New-Object Windows.Forms.DataObject
    $d.SetData([Windows.Forms.DataFormats]::UnicodeText, $Text)
    foreach ($name in 'ExcludeClipboardContentFromMonitorProcessing', 'CanIncludeInClipboardHistory', 'CanUploadToCloudClipboard') {
        $d.SetData($name, (New-Object IO.MemoryStream (, [byte[]](0, 0, 0, 0))))
    }
    [Windows.Forms.Clipboard]::SetDataObject($d, $true, 5, 100)
}
function Get-ClipboardText { Add-Type -AssemblyName System.Windows.Forms; [Windows.Forms.Clipboard]::GetText() }
function Clear-OurClipboard { try { if ((Get-ClipboardText).Trim().StartsWith($mark)) { [Windows.Forms.Clipboard]::Clear() } } catch { } }

function New-PrivateFolder {
    $folder = Join-Path ([IO.Path]::GetTempPath()) ('pp-' + [IO.Path]::GetRandomFileName())
    foreach ($cloud in @($env:OneDrive, $env:OneDriveConsumer, $env:OneDriveCommercial)) {
        if ($cloud -and $folder.StartsWith($cloud.TrimEnd('\') + '\', 'OrdinalIgnoreCase')) { Stop-Here 'The temporary folder is copied to OneDrive, so no key was made.' }
    }
    New-Item -ItemType Directory $folder | Out-Null
    & icacls.exe $folder /inheritance:r /grant:r "$($env:USERDOMAIN)\$($env:USERNAME):(OI)(CI)F" | Out-Null
    if ($LASTEXITCODE -ne 0) { Remove-Item $folder; Stop-Here 'Could not make a private folder, so no key was made.' }
    $folder
}
function Remove-Work {
    if (-not $work -or -not (Test-Path $work)) { return }
    Get-ChildItem $work -File | ForEach-Object {
        [IO.File]::WriteAllBytes($_.FullName, (New-Object byte[] $_.Length))
        Remove-Item $_.FullName -Force
    }
    Remove-Item $work -Force
}

# The public half, from the private file, as a line for src/autocue/update_keys. Nothing if it isn't a key of ours.
function Get-PublicLine($file) {
    $public = & $env:ComSpec /d /c "`"`"$tool`" -y -P `"`" -f `"$file`" 2>nul`""
    if ($LASTEXITCODE -ne 0 -or "$public" -notmatch '^ssh-ed25519 \S+') { return $null }
    "$signer namespaces=`"$space`" " + ((("$public".Trim() -split ' ')[0..1]) -join ' ')
}

function Test-Secret {
    $r = Invoke-Gh "api repos/$Repo/environments/release/secrets"
    $r.Ok -and @(($r.Out | ConvertFrom-Json).secrets | Where-Object { $_.name -eq 'SIGNING_KEY' }).Count -gt 0
}

function Save-ToGitHub([string]$Private, [bool]$Replace) {
    Say ''
    Say "On GitHub, in $Repo, I will now:" White
    Say '  1. make an environment called "release" that only version tags can use'
    Say "  2. set it so nothing in it runs until you ($($me.login)) press Approve"
    Say $(if ($Replace) { '  3. REPLACE the signing key that is in it' } else { '  3. put the signing key in it, as a secret nobody can read back' })
    Say 'Nothing is published, and no code is changed.'
    Ask-Yes 'All right?'
    $body = @{ wait_timer = 0; prevent_self_review = $false; reviewers = @(@{ type = 'User'; id = $me.id })
        deployment_branch_policy = @{ protected_branches = $false; custom_branch_policies = $true } } | ConvertTo-Json -Depth 5 -Compress
    $r = Invoke-Gh "api --method PUT repos/$Repo/environments/release --input -" $body
    if (-not $r.Ok) { Stop-Here "GitHub refused the environment, so the key was not sent: $($r.Err)" }
    $rules = "repos/$Repo/environments/release/deployment-branch-policies"
    $have = @((Get-Gh $rules).branch_policies)
    if (-not ($have | Where-Object { $_.name -eq 'v*' -and $_.type -eq 'tag' })) {
        $r = Invoke-Gh "api --method POST $rules --input -" '{"name":"v*","type":"tag"}'
        if (-not $r.Ok) { Stop-Here "GitHub refused the rule about version tags, so the key was not sent: $($r.Err)" }
    }
    # Look before the key goes in: it waits for you, and only for version tags
    $env1 = Get-Gh "repos/$Repo/environments/release"
    $who = @($env1.protection_rules | Where-Object { $_.type -eq 'required_reviewers' } | ForEach-Object { $_.reviewers } | ForEach-Object { $_.reviewer.id })
    $have = @((Get-Gh $rules).branch_policies)
    if ($who.Count -ne 1 -or $who[0] -ne $me.id) { Stop-Here 'The environment does not wait for your approval, so the key was not sent.' }
    if ($have.Count -ne 1 -or $have[0].name -ne 'v*' -or $have[0].type -ne 'tag') { Stop-Here 'The environment can be used by more than version tags, so the key was not sent. Look at Settings, Environments, release on GitHub.' }
    $r = Invoke-Gh "secret set SIGNING_KEY --env release --repo $Repo" $Private
    if (-not $r.Ok) { Stop-Here "GitHub refused the key: $($r.Err)" }
    if (-not (Test-Secret)) { Stop-Here 'GitHub took the key but does not show it. Run this again and choose 2.' }
    Say 'The key is on GitHub, and waits for your Approve each time.' Green
}

function Save-Public($line) {
    $file = Join-Path $Leave 'public key (safe to share).txt'
    [IO.File]::WriteAllText($file, "$line`n")
    Say ''
    Say 'This is the public half. It is not a secret, and goes into the prompter:' White
    Say "  $line"
    Say "It is also in `"$file`", where Claude can pick it up."
}

function New-Key {
    $there = Test-Secret
    if ($there) {
        Say 'There is a key on GitHub already. A new one can only take over once every prompter has been told about it,' Yellow
        Say 'so I will make the next key and help you save it, and leave the one on GitHub alone.' Yellow
        Ask-Yes 'Make the next key?'
    }
    $script:work = New-PrivateFolder
    $file = Join-Path $work 'key'
    & $env:ComSpec /d /c "`"`"$tool`" -q -t ed25519 -N `"`" -C PiPrompter-updates -f `"$file`"`""
    $line = if (Test-Path $file) { Get-PublicLine $file }
    if (-not $line) { Stop-Here 'Windows could not make the key.' }
    $private = [IO.File]::ReadAllText($file)
    $one = $mark + [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($private))
    Remove-Work
    Say ''
    Say 'The key is made. GitHub never shows a key again, so your password manager must have a copy.' White
    Say 'I will put it on the clipboard. In your password manager make an entry called "PiPrompter update key",'
    Say 'paste it in as the password, and save. Do not paste it anywhere else, and never into a chat, mine included.'
    Read-Host 'Press Enter to put it on the clipboard' | Out-Null
    Set-PrivateClipboard $one
    Read-Host 'Press Enter once it is saved' | Out-Null
    Clear-OurClipboard
    Say 'Now let us see that the copy is good: copy it FROM your password manager.'
    while ($true) {
        $typed = (Read-Host 'Press Enter once you have copied it (or type stop)').Trim()
        if ($typed -eq 'stop') { Stop-Here 'Stopped. That key was never used, and is gone from this PC. Delete the entry in your password manager.' }
        $same = (Get-ClipboardText).Trim() -ceq $one
        Clear-OurClipboard
        if ($same) { break }
        Say 'That is not the same. Copy the whole of it and try again.' Yellow
    }
    Say 'The copy is good.' Green
    if (-not $there) { Save-ToGitHub $private $false }
    Save-Public $line
    if ($there) { Say 'Next: a release signed with the OLD key has to bring this line to every prompter. Then run this again and choose 2.' Yellow }
}

function Restore-Key {
    Say 'Copy the key from your password manager (the entry "PiPrompter update key").'
    Read-Host 'Press Enter once you have copied it' | Out-Null
    $text = (Get-ClipboardText).Trim()
    Clear-OurClipboard
    if (-not $text.StartsWith($mark)) { Stop-Here 'That is not a PiPrompter update key. Nothing was changed.' }
    try { $private = [Text.Encoding]::ASCII.GetString([Convert]::FromBase64String($text.Substring($mark.Length))) }
    catch { Stop-Here 'Part of the key is missing. Copy the whole of it. Nothing was changed.' }
    $script:work = New-PrivateFolder
    $file = Join-Path $work 'key'
    [IO.File]::WriteAllText($file, $private)
    $line = Get-PublicLine $file
    Remove-Work
    if (-not $line) { Stop-Here 'Part of the key is missing. Copy the whole of it. Nothing was changed.' }
    Save-ToGitHub $private (Test-Secret)
    Save-Public $line
}

$code = 0
try {
    if (-not (Test-Path $tool)) { Stop-Here 'Windows is missing OpenSSH. Add "OpenSSH Client" in Settings, Optional features, then run this again.' }
    $ghPath = (Get-Command $Gh -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1).Source
    if (-not $ghPath) { Stop-Here 'The GitHub program (gh) is not on this PC. Get it from https://cli.github.com, then run this again.' }
    if (-not (Invoke-Gh 'auth status --hostname github.com').Ok) { Stop-Here 'You are not signed in to GitHub here. Open a terminal, run: gh auth login   then run this again.' }
    $me = Get-Gh 'user'
    $about = Get-Gh "repos/$Repo"
    if (-not $about.permissions.admin) { Stop-Here "You are signed in as $($me.login), who does not own $Repo." }
    if ($about.private) { Stop-Here "$Repo is private. On a free account GitHub only waits for an approval in a public one, so nothing was done." }
    Say 'THE KEY THAT PROVES AN UPDATE CAME FROM YOU' White
    Say "Signed in to GitHub as $($me.login)."
    Say 'Whoever gets into your GitHub account could send your prompters an update, so turn on two-factor sign-in:' Yellow
    Say '  https://github.com/settings/security' Yellow
    if ($me.two_factor_authentication -eq $false) { Stop-Here 'GitHub says two-factor sign-in is off. Turn it on there first, then run this again.' }
    Say ''
    Say '  1  Make a key (the first time, or to change it later)'
    Say '  2  Put a key back on GitHub from your password manager'
    Say '  Anything else: leave'
    switch ((Read-Host 'Which').Trim()) {
        '1' { New-Key }
        '2' { Restore-Key }
        default { Stop-Here 'Nothing was done.' }
    }
    Say ''
    Say 'Finished. No copy of the key is left on this PC.' Green
} catch [OperationCanceledException] {
    Say ''
    Say $_.Exception.Message Yellow
    $code = 1
} catch {
    Say ''
    Say "Something went wrong: $($_.Exception.Message)" Yellow
    $code = 1
} finally {
    Remove-Work
    Clear-OurClipboard
    $private = $one = $text = $null
}
exit $code
