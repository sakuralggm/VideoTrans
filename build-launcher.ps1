# Rebuild the small Windows GUI launcher with the Windows .NET Framework compiler.
$ErrorActionPreference = 'Stop'
$projectRoot = $PSScriptRoot
$buildDirectory = Join-Path $projectRoot 'work/launcher-build'
New-Item -ItemType Directory -Path $buildDirectory -Force | Out-Null
$compiler = Join-Path $env:WINDIR 'Microsoft.NET/Framework64/v4.0.30319/csc.exe'
if (-not (Test-Path -LiteralPath $compiler)) {
    $compiler = Join-Path $env:WINDIR 'Microsoft.NET/Framework/v4.0.30319/csc.exe'
}
if (-not (Test-Path -LiteralPath $compiler)) { throw 'Windows .NET Framework 4.x compiler not found.' }

# Draw the project's existing favicon design as a multi-resolution Windows icon.
Add-Type -AssemblyName System.Drawing
$iconStream = [System.IO.MemoryStream]::new()
$iconWriter = [System.IO.BinaryWriter]::new($iconStream)
$sizes = @(16, 32, 48, 64, 128, 256)
$frames = @()
foreach ($size in $sizes) {
    $bitmap = [System.Drawing.Bitmap]::new($size, $size)
    $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
    $path = [System.Drawing.Drawing2D.GraphicsPath]::new()
    $brush = [System.Drawing.SolidBrush]::new([System.Drawing.ColorTranslator]::FromHtml('#377bf6'))
    $pen = [System.Drawing.Pen]::new([System.Drawing.Color]::White, 5)
    $png = [System.IO.MemoryStream]::new()
    try {
        $graphics.SmoothingMode = [System.Drawing.Drawing2D.SmoothingMode]::AntiAlias
        $graphics.ScaleTransform($size / 64.0, $size / 64.0)
        $path.AddArc(0, 0, 32, 32, 180, 90)
        $path.AddArc(32, 0, 32, 32, 270, 90)
        $path.AddArc(32, 32, 32, 32, 0, 90)
        $path.AddArc(0, 32, 32, 32, 90, 90)
        $path.CloseFigure()
        $graphics.FillPath($brush, $path)
        $pen.StartCap = [System.Drawing.Drawing2D.LineCap]::Round
        $pen.EndCap = [System.Drawing.Drawing2D.LineCap]::Round
        $graphics.DrawLine($pen, 17, 27, 17, 37)
        $graphics.DrawLine($pen, 27, 17, 27, 47)
        $graphics.DrawLine($pen, 37, 22, 37, 42)
        $graphics.DrawLine($pen, 47, 27, 47, 37)
        $bitmap.Save($png, [System.Drawing.Imaging.ImageFormat]::Png)
        $frames += ,$png.ToArray()
    }
    finally {
        $png.Dispose(); $pen.Dispose(); $brush.Dispose(); $path.Dispose()
        $graphics.Dispose(); $bitmap.Dispose()
    }
}
try {
    $iconWriter.Write([uint16]0)
    $iconWriter.Write([uint16]1)
    $iconWriter.Write([uint16]$sizes.Count)
    $offset = 6 + 16 * $sizes.Count
    for ($index = 0; $index -lt $sizes.Count; $index++) {
        $dimension = if ($sizes[$index] -eq 256) { 0 } else { $sizes[$index] }
        $iconWriter.Write([byte]$dimension); $iconWriter.Write([byte]$dimension)
        $iconWriter.Write([uint16]0); $iconWriter.Write([uint16]1); $iconWriter.Write([uint16]32)
        $iconWriter.Write([uint32]$frames[$index].Length); $iconWriter.Write([uint32]$offset)
        $offset += $frames[$index].Length
    }
    foreach ($frame in $frames) { $iconWriter.Write([byte[]]$frame) }
    $iconWriter.Flush()
    $iconPath = Join-Path $buildDirectory 'VideoTrans.ico'
    [System.IO.File]::WriteAllBytes($iconPath, $iconStream.ToArray())
}
finally { $iconWriter.Dispose(); $iconStream.Dispose() }

$output = Join-Path $projectRoot 'VideoTrans.exe'
$frameworkDirectory = Split-Path $compiler
& $compiler /nologo /codepage:65001 /target:winexe /platform:anycpu /optimize+ "/out:$output" "/win32icon:$iconPath" "/win32manifest:$(Join-Path $projectRoot 'launcher/launcher.manifest')" /reference:System.Web.Extensions.dll "/reference:$(Join-Path $frameworkDirectory 'WPF/PresentationFramework.dll')" "/reference:$(Join-Path $frameworkDirectory 'WPF/PresentationCore.dll')" "/reference:$(Join-Path $frameworkDirectory 'WPF/WindowsBase.dll')" /reference:System.Xaml.dll (Join-Path $projectRoot 'launcher/Launcher.cs')
if ($LASTEXITCODE -ne 0) { throw 'Launcher compilation failed.' }
Write-Output "Built: $output"
