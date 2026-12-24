# Install Bello on Windows without installing Python or pipx first. In PowerShell:
#
#   powershell -ExecutionPolicy ByPass -c "irm https://raw.githubusercontent.com/Makson179/Bello/main/bello/dev/scripts/install.ps1 | iex"
#
# When uv is missing, this installs it with Astral's official installer. Then it runs
# `uv tool install bello`; uv downloads its own Python 3.11+ when this computer has none.
# Running it again upgrades Bello.
#
# BELLO_INSTALL_SPEC      what to install instead of "bello": a version ("bello==0.8.1") or a wheel file
# BELLO_INSTALL_DRY_RUN=1 print each step instead of running it
# uv's own settings apply as usual, e.g. UV_INSTALL_DIR, UV_NO_MODIFY_PATH, UV_TOOL_DIR,
# UV_TOOL_BIN_DIR, UV_PYTHON_INSTALL_DIR, UV_CACHE_DIR.

function Install-Bello {
    # Function scope: `irm | iex` runs this in the user's own session, whose settings stay as they were.
    $ErrorActionPreference = 'Stop'
    $spec = if ($env:BELLO_INSTALL_SPEC) { $env:BELLO_INSTALL_SPEC } else { 'bello' }
    # The Python versions Bello is tested on; uv uses one that is installed, or downloads the newest.
    $pythonVersions = '>=3.11,<3.15'
    $dryRun = [bool]$env:BELLO_INSTALL_DRY_RUN
    $onWindows = ($PSVersionTable.PSEdition -eq 'Desktop') -or $IsWindows
    if (-not $onWindows) {
        throw 'install.ps1 is for Windows; on macOS and Linux run install.sh.'
    }

    function Find-Uv {
        $command = Get-Command uv -CommandType Application -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($command) { return $command.Source }
        if ($env:UV_INSTALL_DIR) {
            $candidates = @((Join-Path $env:UV_INSTALL_DIR 'uv.exe'), (Join-Path $env:UV_INSTALL_DIR 'bin\uv.exe'))
        } else {
            $candidates = @((Join-Path $HOME '.local\bin\uv.exe'), (Join-Path $HOME '.cargo\bin\uv.exe'))
        }
        foreach ($candidate in $candidates) {
            if (Test-Path -LiteralPath $candidate -PathType Leaf) { return $candidate }
        }
        return $null
    }

    $uv = Find-Uv
    if ($uv) {
        Write-Host "Using uv: $uv"
    } else {
        Write-Host "uv (Astral's Python tool installer) is not installed; installing it with Astral's official installer..."
        # Astral's documented command, in a child PowerShell of the same kind as this one.
        $shell = (Get-Process -Id $PID).Path
        $arguments = @('-NoProfile', '-ExecutionPolicy', 'ByPass', '-Command', 'irm https://astral.sh/uv/install.ps1 | iex')
        if ($dryRun) {
            Write-Host "  would run: $shell $($arguments -join ' ')"
            $uv = 'uv'
        } else {
            & $shell @arguments
            if ($LASTEXITCODE -ne 0) { throw "the uv installer failed (exit code $LASTEXITCODE)" }
            $uv = Find-Uv
            if (-not $uv) { throw 'uv was installed but cannot be found; open a new terminal and run this again.' }
        }
    }

    Write-Host "Installing $spec with uv (it brings Python 3.11+ if this computer has none)..."
    $install = @('tool', 'install', '--upgrade', '--python', $pythonVersions, $spec)
    if ($dryRun) {
        Write-Host "  would run: $uv $($install -join ' ')"
    } else {
        & $uv @install
        if ($LASTEXITCODE -ne 0) { throw "uv could not install $spec (exit code $LASTEXITCODE)" }
    }

    $binDir = $env:UV_TOOL_BIN_DIR
    if (-not $binDir -and -not $dryRun) {
        # No stderr redirection: Windows PowerShell would turn a uv warning into an error.
        try { $binDir = (& $uv tool dir --bin | Select-Object -First 1) } catch { $binDir = $null }
    }
    Write-Host ''
    if ($dryRun) {
        Write-Host 'Dry run: nothing was installed.'
    } elseif ($binDir) {
        Write-Host "Bello is installed in $binDir."
        $onPath = ($env:PATH -split ';') | Where-Object { $_ -and ($_.TrimEnd('\') -ieq $binDir.TrimEnd('\')) }
        if (-not $onPath) {
            Write-Host 'That folder is not on your PATH yet: open a new terminal (or run  uv tool update-shell  once).'
        }
    } else {
        Write-Host 'Bello is installed.'
    }
    Write-Host 'Next, in your project''s folder:  bello "your task"'
}

Install-Bello
