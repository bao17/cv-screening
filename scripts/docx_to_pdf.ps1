# Đổi khoảng 70% CV giả lập (.docx) sang PDF bằng Microsoft Word, xóa bản .docx đã đổi, giữ 30% dạng DOCX.
# Chạy sau gen_synthetic_cvs.py:  powershell -ExecutionPolicy Bypass -File scripts\docx_to_pdf.ps1  (mặc định CV\DA, CV\BA)
param([string[]]$Folders = @("CV\DA", "CV\BA"), [int]$KeepEvery = 3)
$root = Split-Path -Parent $PSScriptRoot
$word = New-Object -ComObject Word.Application
$word.Visible = $false
try {
    foreach ($f in $Folders) {
        $dir = Join-Path $root $f
        $files = Get-ChildItem -Path $dir -Filter "GL-*.docx" | Sort-Object Name
        $i = 0; $n = 0
        foreach ($file in $files) {
            $i++
            if ($i % $KeepEvery -eq 0) { continue }   # cứ 3 file giữ 1 file DOCX
            $doc = $word.Documents.Open($file.FullName, $false, $true)
            $doc.SaveAs([ref]([IO.Path]::ChangeExtension($file.FullName, ".pdf")), [ref]17)
            $doc.Close([ref]$false)
            Remove-Item -LiteralPath $file.FullName
            $n++
        }
        Write-Output "$dir : $n PDF, $($files.Count - $n) DOCX"
    }
} finally {
    $word.Quit()
}
