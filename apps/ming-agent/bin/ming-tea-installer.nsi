Unicode True
ManifestDPIAware True
RequestExecutionLevel user
!include "FileFunc.nsh"
!include "LogicLib.nsh"
InstallDir "$LOCALAPPDATA\Programs\Ming Tea"
Name "Ming Tea"
OutFile "${OUT}"

Page directory
Page instfiles
UninstPage uninstConfirm
UninstPage instfiles

Function .onInit
  ${GetParameters} $R0
  ${GetOptions} "$R0" "/WAITPID=" $R1
  ${If} $R1 != ""
    System::Call 'kernel32::OpenProcess(i 0x00100000, i 0, i $R1) p .r2'
    ${If} $2 != 0
      System::Call 'kernel32::WaitForSingleObject(p r2, i 0xFFFFFFFF) i .r3'
      System::Call 'kernel32::CloseHandle(p r2)'
    ${EndIf}
  ${EndIf}
FunctionEnd

Section "Ming Tea"
  SetShellVarContext current
  SetOutPath "$INSTDIR"
  File /r "Ming Tea\*"
  CreateDirectory "$SMPROGRAMS\Ming Tea"
  CreateShortCut "$SMPROGRAMS\Ming Tea\Ming Tea.lnk" "$INSTDIR\Ming Tea.cmd"
  CreateShortCut "$DESKTOP\Ming Tea.lnk" "$INSTDIR\Ming Tea.cmd"
  WriteUninstaller "$INSTDIR\Uninstall Ming Tea.exe"
  ${IfNot} ${Silent}
    ExecShell "" "$INSTDIR\Ming Tea.cmd"
  ${EndIf}
SectionEnd

Section "Uninstall"
  SetShellVarContext current
  Delete "$SMPROGRAMS\Ming Tea\Ming Tea.lnk"
  RMDir "$SMPROGRAMS\Ming Tea"
  Delete "$DESKTOP\Ming Tea.lnk"
  RMDir /r "$INSTDIR"
SectionEnd
