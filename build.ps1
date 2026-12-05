$ErrorActionPreference = 'Stop'
$projectPath = $PSScriptRoot
$appName = 'TDL' + [char]0x76f8 + [char]0x518c + [char]0x52a9 + [char]0x624b
$requiredBins = @('tdl.exe', 'tdl-io.exe', 'ffmpeg.exe', 'ffprobe.exe')
foreach ($binName in $requiredBins) {
    $binPath = Join-Path $projectPath ('bin\' + $binName)
    if (!(Test-Path -LiteralPath $binPath -PathType Leaf)) {
        throw "Missing bin\$binName. Download the tool from its official source and place it in bin before building."
    }
}
$requirementsPath = Join-Path $projectPath 'requirements-build.txt'
if (!(Test-Path -LiteralPath $requirementsPath -PathType Leaf)) { throw 'Missing requirements-build.txt' }
$existingRelease = Join-Path $projectPath 'release'
foreach ($userDataName in @('data', 'config.json', 'tags.json', 'history.json', 'tdl_home', 'logs', 'work')) {
    if (Test-Path -LiteralPath (Join-Path $existingRelease $userDataName)) {
        throw 'Existing runtime data detected. Back up and move the release folder before rebuilding.'
    }
}
$env:PYTHONPATH = Join-Path $projectPath 'build_deps'
$env:PYINSTALLER_CONFIG_DIR = Join-Path $projectPath 'build_cache'
$env:TEMP = Join-Path $projectPath 'build_temp'
$env:TMP = $env:TEMP
New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null
$pythonProbe = & python -c "import PIL, PyInstaller" 2>&1
if ($LASTEXITCODE -ne 0) {
    throw "Build dependencies are missing. Run: python -m pip install -r requirements-build.txt"
}
$releaseDirectory = Join-Path $projectPath 'release'
New-Item -ItemType Directory -Force -Path $releaseDirectory | Out-Null
$exePath = Join-Path $releaseDirectory ($appName + '.exe')
$argsList = @('-m', 'PyInstaller', '--noconfirm', '--windowed', '--onefile', '--name', $appName,
    '--distpath', $releaseDirectory, '--workpath', (Join-Path $projectPath 'build'),
    '--specpath', (Join-Path $projectPath 'build'), '--paths', (Join-Path $projectPath 'src'),
    '--add-binary', ((Join-Path $projectPath 'bin\tdl.exe') + ';bin'),
    '--add-binary', ((Join-Path $projectPath 'bin\tdl-io.exe') + ';bin'),
    '--add-binary', ((Join-Path $projectPath 'bin\tdl-io.exe') + ';.'),
    '--add-binary', ((Join-Path $projectPath 'bin\ffmpeg.exe') + ';bin'),
    '--add-binary', ((Join-Path $projectPath 'bin\ffprobe.exe') + ';bin'),
    '--hidden-import', 'qrcode', '--hidden-import', 'qrcode.image.pil',
    '--exclude-module', 'numpy', '--exclude-module', 'matplotlib', '--exclude-module', 'pandas',
    '--exclude-module', 'scipy', '--exclude-module', 'IPython', '--exclude-module', 'pytest',
    (Join-Path $projectPath 'src\app.py'))
& python @argsList
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller build failed' }
Copy-Item -LiteralPath (Join-Path $projectPath 'README.md') -Destination (Join-Path $releaseDirectory 'README.md')
Copy-Item -LiteralPath (Join-Path $projectPath 'THIRD_PARTY.md') -Destination (Join-Path $releaseDirectory 'THIRD_PARTY.md')
Copy-Item -LiteralPath (Join-Path $projectPath 'LICENSE') -Destination (Join-Path $releaseDirectory 'LICENSE')
Copy-Item -LiteralPath (Join-Path $projectPath 'licenses') -Destination $releaseDirectory -Recurse -Force
if (!(Test-Path -LiteralPath $exePath -PathType Leaf)) { throw "Missing output: $exePath" }
Write-Output $exePath
