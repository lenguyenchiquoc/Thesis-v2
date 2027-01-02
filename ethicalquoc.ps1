$drive = $PSScriptRoot.Substring(0, 1).ToLower()
$rest = $PSScriptRoot.Substring(2) -replace '\\', '/'
$wslPath = "/mnt/$drive$rest"

wsl -d Ubuntu --cd $wslPath -- python3 main.py @args
# Pass the CLI's exit code through (2027-01-02): without this, powershell -File returned 0
# even when the Python process crashed.
exit $LASTEXITCODE
