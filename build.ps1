param([string] $DistPath = "dist")

$ErrorActionPreference = 'Stop'
Push-Location $PSScriptRoot
try {
    $projectPython = Join-Path $PSScriptRoot '.venv/Scripts/python.exe'
    $qtTranslations = Join-Path $PSScriptRoot '.venv/Lib/site-packages/PySide6/translations/qtbase_ru.qm'
    & $projectPython -m PyInstaller --noconfirm --clean --windowed --onefile --noupx `
        --name GymTracker --specpath build --distpath $DistPath `
        --icon "$PSScriptRoot/gym_tracker/assets/gym_tracker.ico" `
        --add-data "$PSScriptRoot/gym_tracker/assets:gym_tracker/assets" `
        --add-data "${qtTranslations}:PySide6/translations" `
        main.py
    if ($LASTEXITCODE -ne 0) {
        throw "PyInstaller завершился с кодом $LASTEXITCODE."
    }
} finally {
    Pop-Location
}
