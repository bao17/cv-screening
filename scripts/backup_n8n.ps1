# Sao lưu n8n (workflow, credential đã mã hóa, khóa mã hóa) ra thư mục backups\n8n\<ngày giờ> của dự án.
# Lý do: ngày 22/11/2026 ổ dữ liệu của Docker Desktop (docker_data.vhdx) bị mất sau lỗi WSL, kéo theo toàn bộ
# volume n8n_data (tài khoản, credential, lịch sử chạy). Workflow còn trong git nhưng credential phải nhập lại.
#
# Chạy (PowerShell, trong thư mục dự án, khi container cv-screening-n8n đang chạy):
#     powershell -ExecutionPolicy Bypass -File scripts\backup_n8n.ps1
#
# Thư mục backups\ KHÔNG đưa lên git: credentials.json + file config (chứa khóa mã hóa) đi cùng nhau là giải mã được
# mật khẩu Gmail, App Secret Lark, khóa API. Giữ bản sao lưu ở nơi an toàn.
#
# Khôi phục vào n8n mới (sau khi chạy docker compose up -d, CHƯA tạo credential nào):
#     docker cp backups\n8n\<bản>\config cv-screening-n8n:/home/node/.n8n/config
#     docker restart cv-screening-n8n
#     docker cp backups\n8n\<bản> cv-screening-n8n:/tmp/restore
#     docker exec -u node cv-screening-n8n n8n import:credentials --input=/tmp/restore/credentials.json
#     docker exec -u node cv-screening-n8n n8n import:workflow --separate --input=/tmp/restore/workflows
#     docker exec -u node cv-screening-n8n n8n update:workflow --id=PWEPLI5NtDKUMiqm --active=true
#     docker exec -u node cv-screening-n8n n8n update:workflow --id=ViTriMoiLarkJD01 --active=true
#     docker restart cv-screening-n8n
# Node Lark cộng đồng cài lại theo docs\huong-dan-n8n.md (mục Khôi phục).
$ErrorActionPreference = 'Stop'
$root = Split-Path $PSScriptRoot -Parent
$dest = Join-Path $root ("backups\n8n\" + (Get-Date -Format 'yyyy-MM-dd_HHmm'))
New-Item -ItemType Directory -Force $dest | Out-Null

docker exec -u node cv-screening-n8n sh -c "rm -rf /tmp/bk && mkdir -p /tmp/bk/workflows && n8n export:workflow --all --separate --output=/tmp/bk/workflows >/dev/null && n8n export:credentials --all --output=/tmp/bk/credentials.json >/dev/null && cp /home/node/.n8n/config /tmp/bk/config"
if ($LASTEXITCODE -ne 0) { throw "Xuất dữ liệu từ n8n bị lỗi (container cv-screening-n8n có đang chạy không?)" }
docker cp "cv-screening-n8n:/tmp/bk/." $dest | Out-Null
docker exec -u node cv-screening-n8n rm -rf /tmp/bk

$n = (Get-ChildItem (Join-Path $dest 'workflows') -Filter *.json).Count
Write-Output "Đã sao lưu $n workflow + credential (đã mã hóa) + khóa mã hóa vào: $dest"
