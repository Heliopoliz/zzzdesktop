; ============================================================================
; ZZZ Roskellia Desktop - Shared Theme & Cross-Skin Variables
; ============================================================================

[Variables]
; --- RGB Triples (for dynamic alpha composition, e.g. #ColorPrimary#,180) ---
ColorBg=24,24,28
ColorPrimary=255,198,0
ColorAccent=0,240,255
ColorAccentGreen=190,255,0
ColorActive=255,45,85
ColorText=240,240,240
ColorTextDim=160,164,172
ColorSurface=40,40,46
ColorSurfaceActive=30,30,35

; --- Full RGBA Presets ---
ColorBgRGBA=24,24,28,235
ColorPrimaryRGBA=255,198,0,255
ColorAccentRGBA=0,240,255,255
ColorAccentGreenRGBA=190,255,0,255
ColorActiveRGBA=255,45,85,255
ColorTextRGBA=240,240,240,255
ColorInputBgRGBA=40,40,46,255
ColorInputActiveBgRGBA=30,30,35,255

; --- Geometry & Typography ---
ChamferSize=20
BorderWidth=2
FontDisplay=Orbitron
FontUI=Rajdhani
FontMono=Consolas
FontChinese=Microsoft YaHei UI

; --- Cross-Skin Config Names ---
; Sibling subfolders allow CoreRing and Terminal to stay loaded simultaneously.
FairyRingConfig=#ROOTCONFIG#\04_Fairy_Terminal\CoreRing
FairyTerminalConfig=#ROOTCONFIG#\04_Fairy_Terminal\Terminal

; --- Python Runtime ---
PythonExe=pythonw.exe
