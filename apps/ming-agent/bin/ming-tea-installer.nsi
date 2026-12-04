Unicode True
ManifestDPIAware True
RequestExecutionLevel user
InstallDir "$LOCALAPPDATA\Programs\Ming Tea"
Name "Ming Tea"
OutFile "${OUT}"

Page directory
Page instfiles
UninstPage uninstConfirm
UninstPage instfiles

Section "Ming Tea"
  SetShellVarContext current
  SetOutPath "$INSTDIR"
  File /r "Ming Tea\*"
  CreateDirectory "$SMPROGRAMS\Ming Tea"
  CreateShortCut "$SMPROGRAMS\Ming Tea\Ming Tea.lnk" "$INSTDIR\Ming Tea.cmd"
  CreateShortCut "$DESKTOP\Ming Tea.lnk" "$INSTDIR\Ming Tea.cmd"
  WriteUninstaller "$INSTDIR\Uninstall Ming Tea.exe"
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$SMPROGRAMS\Ming Tea\Ming Tea.lnk"
  RMDir "$SMPROGRAMS\Ming Tea"
  Delete "$DESKTOP\Ming Tea.lnk"
  RMDir /r "$INSTDIR"
SectionEnd
