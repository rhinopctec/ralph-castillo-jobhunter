# Exports the two resumes in candidate/ to PDF. Needs Microsoft Word.
$folder = Join-Path (Split-Path $PSScriptRoot) 'candidate'
$word = New-Object -ComObject Word.Application
$word.Visible = $false
try {
  Get-ChildItem $folder -Filter 'Ralph_Castillo_Resume_*.docx' | ForEach-Object {
    $doc = $word.Documents.Open($_.FullName, $false, $true)
    $doc.ExportAsFixedFormat(($_.FullName -replace 'docx$', 'pdf'), 17)
    "$($_.Name): $($doc.ComputeStatistics(2)) pages"
    $doc.Close($false)
  }
} finally { $word.Quit() }
