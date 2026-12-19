$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName UIAutomationClient, UIAutomationTypes
[Console]::InputEncoding = [System.Text.UTF8Encoding]::new($false)
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$request = [Console]::In.ReadToEnd() | ConvertFrom-Json
function Reply($value) {
    [Console]::WriteLine(($value | ConvertTo-Json -Depth 8 -Compress))
    exit 0
}
$apps = @(Get-Process | Where-Object { $_.ProcessName -eq $request.app -and $_.MainWindowHandle -ne 0 })
if ($apps.Count -ne 1) { Reply @{error='missing'} }
$app = $apps[0]
$windowId = "$($app.Id):$($app.MainWindowHandle)"
if ($request.windowId -and $request.windowId -ne $windowId) { Reply @{error='changed'} }
$window = [Windows.Automation.AutomationElement]::FromHandle($app.MainWindowHandle)
$walker = [Windows.Automation.TreeWalker]::ControlViewWalker
$controls = [Collections.Generic.List[object]]::new()
$lines = [Collections.Generic.List[string]]::new()
$remaining = 480
function Visit($node, $depth) {
    $script:remaining--
    $info = $node.Current
    if ($info.IsPassword -or $info.IsOffscreen) { return }
    $role = $info.ControlType.ProgrammaticName
    $label = [string]$info.Name
    if ($label.Length -gt 120) { $label = $label.Substring(0,120) }
    $action = $null
    $pattern = $null
    if ($role -eq 'ControlType.Text' -and $label) { $lines.Add($label) }
    if ($info.IsEnabled -and $role -eq 'ControlType.Edit' -and
        $node.TryGetCurrentPattern([Windows.Automation.ValuePattern]::Pattern,[ref]$pattern) -and !$pattern.Current.IsReadOnly) {
        $action = 'fill'
        if (!$label) { $label = 'Text field' }
    } elseif ($info.IsEnabled -and $label -and $role -in 'ControlType.Button','ControlType.Hyperlink','ControlType.MenuItem' -and
        $node.TryGetCurrentPattern([Windows.Automation.InvokePattern]::Pattern,[ref]$pattern)) {
        $action = 'click'
    }
    if ($action) {
        $id = $node.GetRuntimeId() -join '.'
        if ($request.item -and $request.item.id -eq $id) {
            if ($request.action -ne $action -or $request.item.label -cne $label -or $request.item.role -ne $role) {
                Reply @{error='changed'}
            }
            if ($action -eq 'fill') { $pattern.SetValue($request.text) } else { $pattern.Invoke() }
            Reply @{windowId=$windowId}
        }
        $controls.Add(@{id=$id;role=$role;label=$label;action=$action})
    }
    if ($depth -ge 18) { return }
    $child = $walker.GetFirstChild($node)
    while ($null -ne $child -and $script:remaining -gt 0 -and $controls.Count -lt 80) {
        Visit $child ($depth + 1)
        $child = $walker.GetNextSibling($child)
    }
}
Visit $window 0
if ($request.item) { Reply @{error='changed'} }
Reply @{windowId=$windowId;title=$window.Current.Name;text=($lines -join "`n");controls=$controls.ToArray();truncated=($remaining -le 0 -or $controls.Count -ge 80)}
