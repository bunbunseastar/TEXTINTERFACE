# 附加包的一键安装 / 卸载。由「安装.cmd」「卸载.cmd」调用，也可以自己在 PowerShell 里运行。
#
# 安装：把这个脚本旁边的附加包文件夹（里面有 addon.toml 的那个）复制到
#       Augustine 的数据文件夹的 addons 里（默认是「文档\Augustine\addons」）。
# 卸载：把数据文件夹的 addons 里的那一份删掉。附加包存下的设置和数据不动。
#
# 数据文件夹的找法和程序一样（src/ati/system/home.py）：设置了环境变量 ATI_HOME 就用它，
# 否则是「文档」文件夹里的 Augustine。
# 只动 <数据文件夹>\addons\<附加包的 id> 这一个文件夹，别的都不碰。
#
# 这个文件要存成带 BOM 的 UTF-8（Windows 自带的 PowerShell 5.1 才认得出里面的中文）。
param(
    [ValidateSet('install', 'uninstall')]
    [string]$Action = 'install',
    # 附加包文件夹在哪里找。不写就是这个脚本所在的文件夹。
    [string]$From = ''
)

$ErrorActionPreference = 'Stop'

$FolderName = 'Augustine'
$AddonsName = 'addons'
$Manifest = 'addon.toml'

function Say([string]$Text = '') { Write-Host ('  ' + $Text) }

function Get-DataFolder {
    if ($env:ATI_HOME) { return [IO.Path]::GetFullPath($env:ATI_HOME) }
    $documents = [Environment]::GetFolderPath('MyDocuments')
    if (-not $documents) { $documents = Join-Path $env:USERPROFILE 'Documents' }
    return Join-Path $documents $FolderName
}

# 从 addon.toml 里读一个写成 名字 = "值" 的项。读不到就是空字符串。
function Read-ManifestValue([string]$Text, [string]$Key) {
    $match = [regex]::Match($Text, '(?m)^\s*' + $Key + '\s*=\s*"([^"]*)"')
    if ($match.Success) { return $match.Groups[1].Value }
    return ''
}

# 这个文件夹里有哪些附加包。每个是 @{ Id; Title; Version; Path }。
function Find-Addons([string]$Folder) {
    $found = @()
    foreach ($item in @(Get-ChildItem -LiteralPath $Folder -Directory -ErrorAction SilentlyContinue)) {
        $manifestPath = Join-Path $item.FullName $Manifest
        if (-not (Test-Path -LiteralPath $manifestPath -PathType Leaf)) { continue }
        $text = [IO.File]::ReadAllText($manifestPath, [Text.Encoding]::UTF8)
        $id = Read-ManifestValue $text 'id'
        # id 和主程序要求的一样：小写字母开头的小写字母、数字、下划线。它会被用作文件夹名，所以不合规矩的不装。
        if ($id -cnotmatch '^[a-z][a-z0-9_]{0,39}$') {
            Say ('跳过「' + $item.Name + '」：它的 addon.toml 里的 id 不对。')
            continue
        }
        $title = Read-ManifestValue $text 'title'
        if (-not $title) { $title = $id }
        $found += @{ Id = $id; Title = $title; Version = (Read-ManifestValue $text 'version'); Path = $item.FullName }
    }
    return , $found
}

function Get-Label($Addon) {
    $label = '附加包「' + $Addon.Title + '」'
    if ($Addon.Version) { $label += $Addon.Version }
    return $label
}

function Same-Path([string]$Left, [string]$Right) {
    $a = [IO.Path]::GetFullPath($Left).TrimEnd('\')
    $b = [IO.Path]::GetFullPath($Right).TrimEnd('\')
    return [string]::Equals($a, $b, [StringComparison]::OrdinalIgnoreCase)
}

function Remove-Folder([string]$Path) {
    if (Test-Path -LiteralPath $Path) { Remove-Item -LiteralPath $Path -Recurse -Force }
}

function Install-Addon($Addon, [string]$AddonsFolder) {
    $label = Get-Label $Addon
    $target = Join-Path $AddonsFolder $Addon.Id
    if (Same-Path $Addon.Path $target) {
        Say ($label + ' 已经在该在的地方了，不用再装。')
        return $true
    }
    $replacing = Test-Path -LiteralPath $target
    # 先复制到旁边的临时文件夹，复制完整了再换上去：中途出错不会留下半个附加包。
    $staging = Join-Path $AddonsFolder ('.' + $Addon.Id + '.installing')
    try {
        New-Item -ItemType Directory -Force -Path $AddonsFolder | Out-Null
        Remove-Folder $staging
        Copy-Item -LiteralPath $Addon.Path -Destination $staging -Recurse -Force
        # 运行时生成的缓存不带过去
        foreach ($cache in @(Get-ChildItem -LiteralPath $staging -Recurse -Directory -Force -Filter '__pycache__' -ErrorAction SilentlyContinue)) {
            Remove-Folder $cache.FullName
        }
        if (-not (Test-Path -LiteralPath (Join-Path $staging $Manifest) -PathType Leaf)) { throw '复制过去的文件不完整。' }
        Remove-Folder $target
        Move-Item -LiteralPath $staging -Destination $target
    }
    catch {
        try { Remove-Folder $staging } catch { }
        Say ($label + ' 没装上：' + $_.Exception.Message)
        Say '如果程序正开着，先把它退出（右键托盘图标 →「退出」），再双击安装一次。'
        return $false
    }
    $script:Changed = $true
    if ($replacing) { Say ($label + ' 装好了（原来那一份已经换成这一份）。') }
    else { Say ($label + ' 装好了。') }
    Say ('位置：' + $target)
    return $true
}

function Uninstall-Addon($Addon, [string]$AddonsFolder) {
    $label = Get-Label $Addon
    $target = Join-Path $AddonsFolder $Addon.Id
    if (Same-Path $Addon.Path $target) {
        Say ($label + ' 就是这个文件夹本身，没法用它卸载自己。把「' + $target + '」这个文件夹删掉就行了。')
        return $false
    }
    if (-not (Test-Path -LiteralPath $target)) {
        Say ($label + ' 本来就没有装（' + $target + ' 不存在）。')
        return $true
    }
    try { Remove-Folder $target }
    catch {
        Say ($label + ' 没卸掉：' + $_.Exception.Message)
        Say '如果程序正开着，先把它退出（右键托盘图标 →「退出」），再双击卸载一次。'
        return $false
    }
    $script:Changed = $true
    Say ($label + ' 卸掉了。')
    Say '它存下的设置和数据没有动，以后再装回来还在。'
    return $true
}

$here = $From
if (-not $here) { $here = $PSScriptRoot }
$data = Get-DataFolder
$addonsFolder = Join-Path $data $AddonsName

Say
$addons = Find-Addons $here
if ($addons.Count -eq 0) {
    Say '这里没有找到附加包。'
    Say '请先把整个压缩包解压出来（不要在压缩包里直接双击），再双击一次。'
    exit 1
}

$ok = $true
$Changed = $false
foreach ($addon in $addons) {
    if ($Action -eq 'install') { $done = Install-Addon $addon $addonsFolder }
    else { $done = Uninstall-Addon $addon $addonsFolder }
    if (-not $done) { $ok = $false }
}

Say
if (-not $ok) { exit 1 }
if ($Changed) {
    if (($Action -eq 'install') -and -not (Test-Path -LiteralPath (Join-Path $data 'config\app.toml') -PathType Leaf)) {
        Say ('提醒：' + $data + ' 里还没有程序的数据（可能还没打开过 Augustine）。')
        Say '附加包已经先放好了，打开程序就会用上。'
    }
    Say '如果 Augustine 正开着：把它退出（右键托盘图标 →「退出」）再打开，才会生效。'
}
exit 0
