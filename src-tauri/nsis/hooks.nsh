!macro NSIS_HOOK_PREINSTALL
  DetailPrint "Stopping running VS Database Host & sidecar processes..."
  nsExec::ExecToLog 'taskkill /F /IM server_sidecar.exe /T'
  nsExec::ExecToLog 'taskkill /F /IM "VS Database Host.exe" /T'
  nsExec::ExecToLog 'taskkill /F /IM vs-database.exe /T'
  Sleep 800
!macroend

!macro NSIS_HOOK_PREUNINSTALL
  DetailPrint "Stopping running VS Database Host & sidecar processes..."
  nsExec::ExecToLog 'taskkill /F /IM server_sidecar.exe /T'
  nsExec::ExecToLog 'taskkill /F /IM "VS Database Host.exe" /T'
  nsExec::ExecToLog 'taskkill /F /IM vs-database.exe /T'
  Sleep 800
!macroend
