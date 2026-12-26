# The window that says Traductor is being updated, for install.ps1 -Update.
#
# It takes over from the app's own (src\traductor\ui\update_window.py), which has to close for its
# files to be replaced: the same size, place, colours and words. It runs beside the installer, in a
# thread of its own, and ends with it. An update never fails because the window could not be shown.

$script:updating = [hashtable]::Synchronized(@{ Shown = $false; Done = $false })

function Show-UpdatingWindow([string]$from, [string]$to) {
    try {
        $space = [runspacefactory]::CreateRunspace()
        $space.ApartmentState = 'STA'
        $space.ThreadOptions = 'ReuseThread'
        $space.Open()
        $space.SessionStateProxy.SetVariable('updating', $script:updating)
        $space.SessionStateProxy.SetVariable('versions', "$from  $([char]0x2192)  $to")
        $space.SessionStateProxy.SetVariable('icon', (Join-Path $PSScriptRoot '..\assets\traductor.ico'))
        $shell = [powershell]::Create()
        $shell.Runspace = $space
        [void]$shell.AddScript({
            Add-Type -AssemblyName PresentationFramework
            $window = [Windows.Markup.XamlReader]::Parse(@'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Title="Traductor" SizeToContent="WidthAndHeight" ResizeMode="CanMinimize" Topmost="True"
        WindowStartupLocation="Manual" Background="#0B1120" FontFamily="Segoe UI"
        UseLayoutRounding="True" TextOptions.TextFormattingMode="Display">
  <Grid Width="420" Height="152">
    <StackPanel Margin="24,24,24,0">
      <StackPanel Orientation="Horizontal">
        <Image x:Name="Icon" Width="40" Height="40" Margin="0,0,14,0" RenderOptions.BitmapScalingMode="HighQuality"/>
        <StackPanel VerticalAlignment="Center">
          <TextBlock Text="Updating Traductor" Foreground="#F8FAFC" FontSize="17" FontWeight="Bold"/>
          <TextBlock x:Name="Versions" Foreground="#94A3B8" FontSize="12" Margin="0,2,0,0"/>
        </StackPanel>
      </StackPanel>
      <ProgressBar IsIndeterminate="True" Height="4" Margin="0,20,0,0" BorderThickness="0"
                   Background="#1E293B" Foreground="#38BDF8"/>
      <TextBlock Text="Traductor opens by itself when it is ready." Foreground="#94A3B8" FontSize="12"
                 Margin="0,22,0,0"/>
    </StackPanel>
  </Grid>
</Window>
'@)
            # The largest picture the file holds; "OnLoad" lets go of the file at once.
            $picture = [Windows.Media.Imaging.BitmapDecoder]::Create(
                [Uri](Resolve-Path -LiteralPath $icon).ProviderPath, 'PreservePixelFormat', 'OnLoad'
            ).Frames | Sort-Object PixelWidth | Select-Object -Last 1
            $window.Icon = $picture
            $window.FindName('Icon').Source = $picture
            $window.FindName('Versions').Text = $versions
            $window.Add_Loaded({  # its size is known, and it has not been seen yet
                $area = [Windows.SystemParameters]::WorkArea
                $window.Left = $area.Left + [Math]::Floor(($area.Width - $window.ActualWidth) / 2)
                $unseen = ($window.ActualWidth - 420) / 2  # Windows' own border: at the sides and below, not above
                $window.Top = $area.Top + [Math]::Floor(($area.Height - $window.ActualHeight + $unseen) / 2)
            })
            $window.Add_ContentRendered({ $updating.Shown = $true })
            # Left open, the window would keep the installer from ending.
            $watch = New-Object Windows.Threading.DispatcherTimer
            $watch.Interval = [TimeSpan]::FromMilliseconds(100)
            $watch.Add_Tick({ if ($updating.Done) { $watch.Stop(); $window.Close() } })
            $watch.Start()
            [void]$window.ShowDialog()
        })
        $script:updatingShell = $shell
        $script:updatingWork = $shell.BeginInvoke()
        # On screen before the app's own window goes, so that there is always one.
        $until = [DateTime]::Now.AddSeconds(3)
        while (-not $updating.Shown -and [DateTime]::Now -lt $until) {
            Start-Sleep -Milliseconds 50
        }
    } catch {
        Write-Host "The window could not be shown ($($_.Exception.Message))."
    }
}

function Close-UpdatingWindow {
    $script:updating.Done = $true
    if ($script:updatingWork) { [void]$script:updatingWork.AsyncWaitHandle.WaitOne(3000) }
}

# Until the new version answers at its address and its own window is there. False if it ended without
# answering: no program of its environment, $environment, is open. One that is only slow is left be.
function Wait-ForTraductor([string]$version, [string]$environment) {
    $address = $env:TRADUCTOR_ADDRESS
    if (-not $address) { $address = 'http://127.0.0.1:18765' }
    $until = [DateTime]::Now.AddSeconds(30)
    $seen = [DateTime]::Now
    while ([DateTime]::Now -lt $until) {
        try {
            $asked = [Net.WebRequest]::Create("$address/health")
            $asked.Proxy = $null
            $asked.Timeout = 2000
            $answer = (New-Object IO.StreamReader($asked.GetResponse().GetResponseStream())).ReadToEnd()
            if (($answer | ConvertFrom-Json).version -eq $version) {
                $until = [DateTime]::Now.AddSeconds(4)
                while (-not (Get-Process -Name pythonw -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowTitle -like 'Traductor*' }) -and [DateTime]::Now -lt $until) {
                    Start-Sleep -Milliseconds 100
                }
                return $true
            }
        } catch { }
        if (Get-Process -Name pythonw -ErrorAction SilentlyContinue | Where-Object { "$($_.Path)".StartsWith($environment, [StringComparison]::OrdinalIgnoreCase) }) {
            $seen = [DateTime]::Now
        } elseif (([DateTime]::Now - $seen).TotalSeconds -gt 4) {
            return $false
        }
        Start-Sleep -Milliseconds 200
    }
    Write-Host "Traductor $version was opened and has not answered yet."
    return $true
}
