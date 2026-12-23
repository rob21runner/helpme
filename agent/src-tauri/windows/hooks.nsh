;; Help Me : relais du code d'appairage.
;; Le dashboard sert l'installeur sous le nom "HelpMe-Installer-ABCD-EFGH.exe".
;; On note ce nom a cote de l'agent : au premier lancement, il en extrait le code
;; et s'appaire tout seul (le fichier est efface ensuite). Rien de secret ici :
;; le code est a usage unique et expire apres 72 h.

;; Arrete l'agent ET son surveillant (voir resilience.rs) ensemble : ferme seul, l'agent serait aussitot
;; relance par le surveillant et l'installation abandonnerait (programme en cours d'utilisation).
!macro HELPME_STOP
  nsExec::Exec '"$SYSDIR\taskkill.exe" /F /T /IM helpme-agent.exe'
  Pop $0
  Sleep 800
!macroend

!macro NSIS_HOOK_PREINSTALL
  !insertmacro HELPME_STOP
!macroend

!macro NSIS_HOOK_POSTINSTALL
  FileOpen $0 "$INSTDIR\installer-name.txt" w
  FileWrite $0 "$EXEFILE"
  FileClose $0
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  !insertmacro HELPME_STOP
  Delete "$INSTDIR\installer-name.txt"
  ;; Module administrateur (service Windows) : on le retire aussi, ce qui demande l'accord UAC.
  ;; Pas pendant une mise a jour (/UPDATE) : le service reste en place.
  ${IfNot} $UpdateMode = 1
    SetRegView 64
    ReadRegStr $1 HKLM "SYSTEM\CurrentControlSet\Services\HelpMeElevation" "ImagePath"
    SetRegView lastused
    ${If} $1 != ""
      ExecShellWait "runas" "$INSTDIR\helpme-agent.exe" "--uninstall-service" SW_HIDE
    ${EndIf}
  ${EndIf}
!macroend
