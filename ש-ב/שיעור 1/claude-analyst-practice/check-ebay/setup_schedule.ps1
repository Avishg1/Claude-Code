# רישום משימה מתוזמנת ב-Windows שמריצה את הסורק כל שעתיים
# הרצה: pwsh -File setup_schedule.ps1      הסרה: pwsh -File setup_schedule.ps1 -Remove
# פריט אחר: pwsh -File setup_schedule.ps1 -Query "Tesla floor mats"   (נרשמת משימה נפרדת לכל פריט)
param([switch]$Remove, [int]$Hours = 2, [string]$Query = '')

$taskName = if ($Query) { 'eBay-Scanner-' + (($Query -replace '[^A-Za-z0-9]+', '-').Trim('-')) } else { 'S3XY-Knob-eBay-Scanner' }

if ($Remove) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false
    Write-Host "המשימה $taskName הוסרה"
    return
}

$py = (Get-Command pythonw -ErrorAction SilentlyContinue).Source
if (-not $py) { $py = (Get-Command python).Source }
$script = Join-Path $PSScriptRoot 'ebay_scanner.py'

$action   = New-ScheduledTaskAction -Execute $py -Argument ("`"$script`"" + $(if ($Query) { " --query `"$Query`"" } else { '' })) -WorkingDirectory $PSScriptRoot
$trigger  = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) -RepetitionInterval (New-TimeSpan -Hours $Hours)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -ExecutionTimeLimit (New-TimeSpan -Minutes 15) -MultipleInstances IgnoreNew

Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings `
    -Description 'סורק eBay ל-S3XY Knob שנשלח לישראל' -Force | Out-Null

Write-Host "נרשמה משימה '$taskName': ריצה ראשונה בעוד דקה ואחר כך כל $Hours שעות."
Write-Host "יומן: $(Join-Path $PSScriptRoot 'logs\scanner.log')"
