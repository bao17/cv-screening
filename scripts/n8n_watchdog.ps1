# Canh chừng n8n: nếu trigger đọc Gmail bị n8n tắt hẳn (mất mạng / DNS lâu hơn ~15 giây lúc nối lại IMAP),
# chờ có mạng trở lại rồi khởi động lại container để trigger bật lại và đọc bù thư chưa đọc.
# Chạy: powershell -ExecutionPolicy Bypass -File scripts\n8n_watchdog.ps1   (để mở trong một tab terminal)
param([string]$Container = "cv-screening-n8n", [int]$EverySeconds = 60)

$pattern = "Failed to reactivate trigger|some triggers failed to activate"
Write-Host "Đang canh n8n ($Container), kiểm tra mỗi $EverySeconds giây. Ctrl+C để dừng."
while ($true) {
    $logs = docker logs --since "$($EverySeconds + 15)s" $Container 2>&1 | Out-String
    if ($logs -match $pattern) {
        Write-Host "$(Get-Date -Format 'HH:mm:ss') Trigger Gmail bị tắt. Chờ có mạng..."
        do {
            Start-Sleep -Seconds 10
            $ok = docker exec $Container node -e "require('dns').lookup('imap.gmail.com',e=>process.exit(e?1:0))" 2>$null
        } while ($LASTEXITCODE -ne 0)
        docker restart $Container | Out-Null
        Write-Host "$(Get-Date -Format 'HH:mm:ss') Đã khởi động lại n8n."
        Start-Sleep -Seconds 60   # bỏ qua log của lần khởi động này
    }
    Start-Sleep -Seconds $EverySeconds
}
