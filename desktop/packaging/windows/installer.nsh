; `cogito` works in any new terminal: the folder with cogito.cmd joins the person's own PATH
; when the app is installed and leaves it when the app is removed. The packaged Python does
; it (core/cogito/setup/command.py): NSIS cuts a long PATH short.

!macro customInstall
  nsExec::Exec '"$INSTDIR\resources\core\python\python.exe" -I -B -m cogito.setup.command add "$INSTDIR\resources\bin"'
  Pop $0
!macroend

!macro customUnInstall
  ${ifNot} ${isUpdated}
    nsExec::Exec '"$INSTDIR\resources\core\python\python.exe" -I -B -m cogito.setup.command remove "$INSTDIR\resources\bin"'
    Pop $0
  ${endIf}
!macroend
