# 会议语音助手 · 启动前检查与安装（由 start.bat 调用）
# 只用 Windows 自带的 PowerShell，电脑上没有 Python 时也能显示说明和清单。
# 测试用参数（双击 start.bat 不会传）：
#   -Root <目录>        指定程序目录
#   -SimulateWindows    在 Linux 上按 Windows 方式查找 Python（只用于测试）
#   -ForceCheck         强制显示说明、下载清单和检测结果（用于预览全新电脑流程）
param(
  [string]$Root = "",
  [switch]$SimulateWindows,
  [switch]$ForceCheck
)

$ErrorActionPreference = "Continue"
try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch {}
try { [Console]::InputEncoding = [System.Text.Encoding]::UTF8 } catch {}
$OutputEncoding = [System.Text.Encoding]::UTF8
$ProgressPreference = "SilentlyContinue"

if (-not $Root) { $Root = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path) }
$Root = (Resolve-Path -LiteralPath $Root).Path
$IsWin = ($env:OS -eq "Windows_NT")
$SearchWin = $IsWin -or $SimulateWindows
$PrivateDir = Join-Path $Root "runtime\python"
$PrivatePy = Join-Path $PrivateDir "python.exe"
$DownloadDir = Join-Path $Root "runtime\downloads"
$Manifest = Get-Content -LiteralPath (Join-Path $Root "installer\packages.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$ModelFile = Join-Path $Root "models\speaker_campplus_zh_cn_16k.onnx"

function Pause-End { Write-Host ""; Read-Host "按回车键关闭" | Out-Null }

function Get-Width([string]$s) {
  $w = 0
  foreach ($c in $s.ToCharArray()) { if ([int]$c -gt 0x2E80) { $w += 2 } else { $w += 1 } }
  return $w
}
function Pad([string]$s, [int]$width) {
  $n = $width - (Get-Width $s)
  if ($n -lt 1) { $n = 1 }
  return $s + (" " * $n)
}
function Fmt-Size([long]$b) {
  if ($b -ge 1048576) { return ("{0:N1} MB" -f ($b / 1048576)) }
  return ("{0:N0} KB" -f ([Math]::Max($b, 1) / 1024))
}
function Fmt-RangeSizes($f) {
  $vals = @()
  foreach ($p in $f.PSObject.Properties) { $vals += [long]$p.Value.size }
  $mn = ($vals | Measure-Object -Minimum).Minimum
  $mx = ($vals | Measure-Object -Maximum).Maximum
  $a = Fmt-Size $mn; $b = Fmt-Size $mx
  if ($a -eq $b) { return $a }
  return ("{0}~{1}" -f $a, $b)
}

function Invoke-Py([string]$exe, [string[]]$argv) {
  try {
    $out = & $exe @argv 2>$null
    $code = $LASTEXITCODE
    return @{ Code = $code; Out = (($out | Out-String).Trim()) }
  } catch {
    return @{ Code = 1; Out = "" }
  }
}

function Test-Candidate([string]$exe, [string[]]$pre, [string]$source) {
  if (-not $exe) { return $null }
  if (-not (Test-Path -LiteralPath $exe)) { return $null }
  if ($exe -match "WindowsApps") { return $null }   # 微软商店的占位程序，不是真正的 Python
  if ($null -eq $pre) { $pre = @() }
  $r = Invoke-Py $exe ($pre + @("-c", "import sys;print('%d.%d.%d %d' % (sys.version_info[0], sys.version_info[1], sys.version_info[2], 64 if sys.maxsize > 2**32 else 32))"))
  if ($r.Code -ne 0 -or -not $r.Out) { return $null }
  $parts = $r.Out.Split(" ")
  if ($parts.Count -lt 2) { return $null }
  try { $v = [version]$parts[0] } catch { return $null }
  $bits = [int]$parts[1]
  $tk = (Invoke-Py $exe ($pre + @("-c", "import tkinter"))).Code -eq 0
  $usable = ($v -ge [version]"3.10") -and ($bits -eq 64) -and $tk
  $why = @()
  if ($v -lt [version]"3.10") { $why += "版本低于 3.10" }
  if ($bits -ne 64) { $why += "是 32 位" }
  if (-not $tk) { $why += "缺少图形界面组件 tkinter" }
  return [pscustomobject]@{ Exe = $exe; Pre = $pre; Version = $parts[0]; Bits = $bits; Tk = $tk; Usable = $usable; Source = $source; Why = ($why -join "、") }
}

function Find-Python {
  $script:foundList = @()
  $seen = @{}
  $add = {
    param($exe, $pre, $src)
    $c = Test-Candidate $exe $pre $src
    if ($c) {
      $key = $c.Exe.ToLower() + "|" + ($c.Pre -join " ")
      if (-not $seen.ContainsKey($key)) { $seen[$key] = 1; $script:foundList += $c }
    }
  }

  # 1. 本程序以前为自己安装的 Python
  & $add $PrivatePy @() "本程序文件夹 runtime\python"

  # 2. PATH 里的 python
  if ($SearchWin) {
    $cmds = @(Get-Command python -All -ErrorAction SilentlyContinue | Where-Object { $_.CommandType -eq "Application" })
    foreach ($c in $cmds) { & $add $c.Source @() "PATH" }
  } else {
    $c = Get-Command python3 -ErrorAction SilentlyContinue
    if ($c) { & $add $c.Source @() "PATH" }
  }

  if ($SearchWin) {
    # 3. py 启动器
    $pyCmds = @(Get-Command py -All -ErrorAction SilentlyContinue | Where-Object { $_.CommandType -eq "Application" })
    foreach ($pc in $pyCmds) {
      $lst = Invoke-Py $pc.Source @("-0p")
      $paths = @()
      if ($lst.Code -eq 0 -and $lst.Out) {
        foreach ($line in ($lst.Out -split "\r?\n")) {
          $m = [regex]::Match($line, "([A-Za-z]:\\.*?python\.exe)", "IgnoreCase")
          if ($m.Success) { $paths += $m.Groups[1].Value.Trim() }
        }
      }
      foreach ($p in $paths) { & $add $p @() "py 启动器" }
      if ($paths.Count -eq 0) { & $add $pc.Source @("-3") "py 启动器" }
    }

    # 4. 注册表里登记的 Python
    foreach ($base in @("HKCU:\Software\Python\PythonCore", "HKLM:\Software\Python\PythonCore", "HKLM:\Software\WOW6432Node\Python\PythonCore")) {
      if (Test-Path $base) {
        foreach ($k in @(Get-ChildItem $base -ErrorAction SilentlyContinue)) {
          $ip = Join-Path $k.PSPath "InstallPath"
          if (Test-Path $ip) {
            $props = Get-ItemProperty $ip -ErrorAction SilentlyContinue
            if ($props.ExecutablePath) { & $add $props.ExecutablePath @() "注册表" }
            elseif ($props."(default)") { & $add (Join-Path $props."(default)" "python.exe") @() "注册表" }
          }
        }
      }
    }

    # 5. 常见安装文件夹（包括装在用户目录、没加 PATH 的）
    $roots = @()
    if ($env:LOCALAPPDATA) { $roots += (Join-Path $env:LOCALAPPDATA "Programs\Python") }
    if ($env:USERPROFILE) { $roots += (Join-Path $env:USERPROFILE "AppData\Local\Programs\Python") }
    if ($env:ProgramFiles) { $roots += $env:ProgramFiles }
    $pfx86 = [Environment]::GetEnvironmentVariable("ProgramFiles(x86)")
    if ($pfx86) { $roots += $pfx86 }
    $roots += @("C:\", "D:\")
    foreach ($r in ($roots | Select-Object -Unique)) {
      if (Test-Path -LiteralPath $r) {
        foreach ($d in @(Get-ChildItem -LiteralPath $r -Directory -Filter "Python3*" -ErrorAction SilentlyContinue)) {
          & $add (Join-Path $d.FullName "python.exe") @() ("安装文件夹 " + $d.FullName)
        }
      }
    }
  }
  return $script:foundList
}

function Select-Python($list) {
  $usable = @($list | Where-Object { $_.Usable })
  if ($usable.Count -eq 0) { return $null }
  $priv = @($usable | Where-Object { $_.Exe -eq $PrivatePy })
  if ($priv.Count -gt 0) { return $priv[0] }
  return $usable[0]
}

# ---------- 组件检测 ----------
$CheckScript = @'
import contextlib, io, json, sys
from importlib import metadata
with open(sys.argv[1], "r", encoding="utf-8") as f:
    items = json.load(f)
res = {}
for dist, mod in items:
    try:
        ver = metadata.version(dist)
    except Exception:
        ver = None
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            __import__(mod)
        imp = True
    except Exception:
        imp = False
    res[dist] = {"version": ver, "import": imp}
try:
    with contextlib.redirect_stdout(io.StringIO()):
        import pip  # noqa
    has_pip = True
except Exception:
    has_pip = False
print(json.dumps({"pip": has_pip, "pkgs": res}))
'@

function Compare-Ver([string]$a, [string]$min) {
  $pa = @(($a -split '[\.\+]') | ForEach-Object { $m = [regex]::Match($_, '^\d+'); if ($m.Success) { [int]$m.Value } else { 0 } })
  $pb = @(($min -split '\.') | ForEach-Object { [int]$_ })
  $n = [Math]::Max($pa.Count, $pb.Count)
  for ($i = 0; $i -lt $n; $i++) {
    $x = if ($i -lt $pa.Count) { $pa[$i] } else { 0 }
    $y = if ($i -lt $pb.Count) { $pb[$i] } else { 0 }
    if ($x -gt $y) { return 1 }
    if ($x -lt $y) { return -1 }
  }
  return 0
}

function Get-PackageStatus($py) {
  $items = @()
  foreach ($t in $Manifest.tops) { $items += ,@([string]$t.dist, [string]$t.module) }
  $json = ConvertTo-Json -InputObject $items -Depth 4 -Compress
  if (-not $json.StartsWith("[")) { $json = "[" + $json + "]" }
  $tmp = Join-Path ([System.IO.Path]::GetTempPath()) ("wma_check_" + [guid]::NewGuid().ToString("N") + ".py")
  $tmpJson = Join-Path ([System.IO.Path]::GetTempPath()) ("wma_items_" + [guid]::NewGuid().ToString("N") + ".json")
  $utf8NoBom = New-Object System.Text.UTF8Encoding $false
  $diag = ""
  $data = $null
  try {
    [System.IO.File]::WriteAllText($tmp, $CheckScript, $utf8NoBom)
    [System.IO.File]::WriteAllText($tmpJson, $json, $utf8NoBom)
    $errTmp = Join-Path ([System.IO.Path]::GetTempPath()) ("wma_err_" + [guid]::NewGuid().ToString("N") + ".txt")
    try {
      $out = & $py.Exe @(@($py.Pre) + @($tmp, $tmpJson)) 2>$errTmp
      $code = $LASTEXITCODE
      $outText = (($out | Out-String).Trim())
      $errText = ""
      if (Test-Path -LiteralPath $errTmp) {
        $errText = (Get-Content -LiteralPath $errTmp -Raw -ErrorAction SilentlyContinue)
        if ($errText) { $errText = $errText.Trim() }
      }
      if ($code -eq 0 -and $outText) {
        try {
          $data = $outText | ConvertFrom-Json
        } catch {
          $diag = "检测脚本返回内容无法解析：" + $_.Exception.Message + "；输出：" + $outText
        }
      } else {
        $diag = "检测脚本执行失败（退出码 " + $code + "）"
        if ($errText) { $diag += "：" + $errText }
      }
    } finally {
      Remove-Item -LiteralPath $errTmp -ErrorAction SilentlyContinue
    }
  } finally {
    Remove-Item -LiteralPath $tmp -ErrorAction SilentlyContinue
    Remove-Item -LiteralPath $tmpJson -ErrorAction SilentlyContinue
  }
  $rows = @()
  foreach ($t in $Manifest.tops) {
    $st = "missing"; $ver = $null
    if ($data) {
      $p = $data.pkgs.($t.dist)
      if ($p) { $ver = $p.version }
      if ($p -and $p.import) {
        if ($ver -and ((Compare-Ver $ver $t.min) -lt 0)) { $st = "upgrade" } else { $st = "ok" }
      } elseif ($ver) { $st = "broken" } else { $st = "missing" }
    }
    if ((-not $IsWin) -and ($t.dist -eq "pyaudiowpatch" -or $t.dist -eq "keyboard")) { $st = "ok" }
    $rows += [pscustomobject]@{ Spec = $t.spec; Dist = $t.dist; Desc = $t.desc; Min = $t.min; Version = $ver; Status = $st }
  }
  $hasPip = $false
  if ($data) { $hasPip = [bool]$data.pip }
  return @{ Rows = $rows; Pip = $hasPip; Error = $diag }
}

# ---------- 显示 ----------
function Show-Intro {
  Write-Host "=============================================================="
  Write-Host " 会议语音助手 · 启动前检查"
  Write-Host "=============================================================="
  Write-Host ""
  Write-Host "【说明】"
  Write-Host " 本程序需要 Python 3.10 或更高版本，以及一些 Python 组件才能运行。"
  Write-Host " 如果这台电脑没有安装 Python，或者装了 Python 但没有加入 PATH，"
  Write-Host " 程序可以自动下载并安装缺少的内容，不需要您手动安装。"
  Write-Host " 下载之前，程序会先列出可能要下载的文件；检测之后、真正下载之前，"
  Write-Host " 还会把缺少的和需要升级的项目列出来，再请您确认一次。"
  Write-Host ""
  Write-Host "【提醒】"
  Write-Host " 1. 下载需要联网，会使用网络流量，并占用一些硬盘空间。"
  Write-Host " 2. Python 来自 Python 官方网站 python.org；组件来自 Python 官方软件源 PyPI。"
  Write-Host " 3. 如果需要安装 Python，只装在本程序的 runtime\python 文件夹里，"
  Write-Host "    不修改系统 PATH，一般不需要管理员权限。"
  Write-Host " 4. 如果电脑上已经装了可用的 Python 3.10+（即使没加 PATH），会直接使用它，不再下载 Python。"
  Write-Host " 5. 不会安装虚拟声卡、VB-Cable、Voicemeeter 或任何驱动程序。"
  Write-Host " 6. 任何一次您选择不同意，程序都会退出，不下载、不安装任何东西。"
  Write-Host ""
}

function Show-FullTable {
  Write-Host "【可能需要下载的文件清单】（已经装好的项目不会重复下载）"
  Write-Host ""
  $c1 = 4; $c2 = 58; $c3 = 30
  Write-Host (" " + (Pad "序号" $c1) + (Pad "文件名称" $c2) + (Pad "功能" $c3) + "文件大小")
  Write-Host (" " + ("-" * 104))
  $i = 1
  $py = $Manifest.python
  Write-Host (" " + (Pad "$i" $c1) + (Pad $py.file $c2) + (Pad "Python 运行环境（含 pip 和 tkinter）" $c3) + (Fmt-Size $py.size))
  Write-Host (" " + (Pad "" $c1) + (Pad "" $c2) + "仅在找不到可用 Python 3.10+ 时下载")
  $i++
  Write-Host (" " + (Pad "$i" $c1) + (Pad $Manifest.getpip.file $c2) + (Pad "给没有 pip 的 Python 补装 pip" $c3) + (Fmt-Size $Manifest.getpip.size))
  Write-Host (" " + (Pad "" $c1) + (Pad "" $c2) + "仅在 Python 没有 pip 且自带修复失败时下载")
  $i++
  foreach ($t in $Manifest.tops) {
    $f = $Manifest.packages.($t.dist).files
    $name = $f.'3.13'.file
    Write-Host (" " + (Pad "$i" $c1) + (Pad $name $c2) + (Pad $t.desc $c3) + (Fmt-RangeSizes $f))
    $i++
    foreach ($d in $t.closure) {
      if ($d -eq $t.dist) { continue }
      $df = $Manifest.packages.$d.files
      $dn = $df.'3.13'.file
      if (-not $dn) { $dn = ($df.PSObject.Properties | Select-Object -First 1).Value.file }
      Write-Host (" " + (Pad "" $c1) + (Pad ("  └ " + $dn) $c2) + (Pad ("└ " + $t.spec + " 的依赖") $c3) + (Fmt-RangeSizes $df))
    }
  }
  Write-Host (" " + ("-" * 104))
  $tot = @()
  foreach ($pv in @('3.10','3.11','3.12','3.13','3.14')) {
    $s = [long]0
    foreach ($p in $Manifest.packages.PSObject.Properties) { if ($p.Value.files.$pv) { $s += [long]$p.Value.files.$pv.size } }
    $tot += $s
  }
  $mn = ($tot | Measure-Object -Minimum).Minimum; $mx = ($tot | Measure-Object -Maximum).Maximum
  Write-Host (" 组件合计（全部缺少时）：约 {0} ~ {1}" -f (Fmt-Size $mn), (Fmt-Size $mx))
  Write-Host (" 如还需安装 Python：再加 {0}（{1}）" -f (Fmt-Size $py.size), $py.file)
  Write-Host " 说明：同一个依赖可能被多个组件共用，清单中会重复列出，但只会下载一次。"
  Write-Host " 文件大小为 2026-12-21 从 PyPI 下载 Windows 64 位安装包实测；不同 Python 版本下载的文件大小略有不同，"
  Write-Host " 所以部分写成范围。“└”开头的是依赖文件。以后软件源更新版本时，文件名和大小可能变化。"
  if (-not (Test-Path -LiteralPath $ModelFile)) {
    Write-Host ""
    Write-Host " [注意] 没有找到随程序附带的声纹模型 models\speaker_campplus_zh_cn_16k.onnx。"
    Write-Host "        程序不会联网下载它，请重新解压完整的压缩包。缺少它时说话人识别会不准确。"
  } else {
    Write-Host " 声纹模型 models\speaker_campplus_zh_cn_16k.onnx 已随程序附带，不需要下载。"
  }
  Write-Host ""
}

function Ask-YesNo([string]$prompt) {
  while ($true) {
    $a = Read-Host $prompt
    if ($null -eq $a) { return $false }
    $a = $a.Trim().ToUpper()
    if ($a -eq "Y" -or $a -eq "YES" -or $a -eq "是") { return $true }
    if ($a -eq "N" -or $a -eq "NO" -or $a -eq "否" -or $a -eq "") { return $false }
    Write-Host " 请输入 Y 或 N。"
  }
}

# ---------- 下载与安装 ----------
function Save-Url([string]$url, [string]$dest) {
  try { [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12 } catch {}
  try {
    Invoke-WebRequest -Uri $url -OutFile $dest -UseBasicParsing
    return (Test-Path -LiteralPath $dest)
  } catch {
    Write-Host (" 下载失败：" + $_.Exception.Message)
    return $false
  }
}

function Install-PrivatePython {
  $py = $Manifest.python
  New-Item -ItemType Directory -Force -Path $DownloadDir | Out-Null
  $dest = Join-Path $DownloadDir $py.file
  Write-Host (" 正在下载 " + $py.file + " ...")
  if (-not (Save-Url $py.url $dest)) { return $false }
  $len = (Get-Item -LiteralPath $dest).Length
  Write-Host (" 下载完成，" + $len + " 字节。")
  $sig = Get-AuthenticodeSignature -LiteralPath $dest -ErrorAction SilentlyContinue
  if ($sig -and $sig.SignerCertificate -and ($sig.SignerCertificate.Subject -notmatch "Python Software Foundation")) {
    Write-Host " [错误] 下载的安装程序签名不是 Python Software Foundation，已停止安装。"
    return $false
  }
  Write-Host " 正在安装 Python 到本程序文件夹 runtime\python（不修改 PATH）..."
  $argStr = '/quiet InstallAllUsers=0 PrependPath=0 Include_launcher=0 InstallLauncherAllUsers=0 Include_test=0 Include_doc=0 Include_tcltk=1 Include_pip=1 Include_dev=0 Shortcuts=0 AssociateFiles=0 TargetDir="' + $PrivateDir + '"'
  $p = Start-Process -FilePath $dest -ArgumentList $argStr -Wait -PassThru
  if (-not (Test-Path -LiteralPath $PrivatePy)) {
    Write-Host (" [错误] Python 安装没有完成，安装程序返回代码 " + $p.ExitCode)
    return $false
  }
  Remove-Item -LiteralPath $dest -ErrorAction SilentlyContinue
  return $true
}

function Ensure-Pip($py) {
  if ((Invoke-Py $py.Exe (@($py.Pre) + @("-m", "pip", "--version"))).Code -eq 0) { return $true }
  Write-Host " 这个 Python 没有 pip，先尝试用 Python 自带的 ensurepip 修复（不联网）..."
  & $py.Exe @(@($py.Pre) + @("-m", "ensurepip", "--upgrade")) | Out-Null
  if ((Invoke-Py $py.Exe (@($py.Pre) + @("-m", "pip", "--version"))).Code -eq 0) { return $true }
  New-Item -ItemType Directory -Force -Path $DownloadDir | Out-Null
  $dest = Join-Path $DownloadDir "get-pip.py"
  Write-Host " 正在下载 get-pip.py ..."
  if (-not (Save-Url $Manifest.getpip.url $dest)) { return $false }
  & $py.Exe @(@($py.Pre) + @($dest))
  return ((Invoke-Py $py.Exe (@($py.Pre) + @("-m", "pip", "--version"))).Code -eq 0)
}

function Start-App($py) {
  Set-Location -LiteralPath $Root
  $pyw = Join-Path (Split-Path -Parent $py.Exe) "pythonw.exe"
  if ((@($py.Pre).Count -eq 0) -and (Test-Path -LiteralPath $pyw)) {
    if ($IsWin) {
      Start-Process -FilePath $pyw -ArgumentList "main.py" -WorkingDirectory $Root | Out-Null
    } else {
      Write-Host ("[测试] 将用 pythonw 启动：" + $pyw)
    }
    exit 0
  }
  if (-not $IsWin) { Write-Host ("[测试] 将用 python 启动：" + $py.Exe); exit 0 }
  & $py.Exe @(@($py.Pre) + @("main.py"))
  if ($LASTEXITCODE -ne 0) { Pause-End }
  exit 0
}

# ======================= 主流程 =======================
Set-Location -LiteralPath $Root

# 先快速检查：如果 Python 和全部组件都已就绪，不再询问，直接启动（不下载任何东西）
# 传 -ForceCheck 时会强制显示说明、下载清单与检测结果（方便在已装好的电脑上预览全新电脑流程）
if (-not $ForceCheck) {
  $qAll = @(Find-Python)
  $qPy = Select-Python $qAll
  if ($qPy) {
    $qStatus = Get-PackageStatus $qPy
    if ($qStatus.Pip -and (@($qStatus.Rows | Where-Object { $_.Status -ne "ok" }).Count -eq 0)) { Start-App $qPy }
  }
}

# 第一次确认：说明、提醒、完整清单
Show-Intro
Show-FullTable
if (-not (Ask-YesNo "是否同意继续，检测这台电脑？（输入 Y 同意，输入 N 退出）")) {
  Write-Host ""
  Write-Host "已取消。没有下载或安装任何内容。"
  Pause-End
  exit 1
}

# 检测结果
Write-Host ""
Write-Host "正在检测这台电脑..."
$all = @(Find-Python)
$py = Select-Python $all
$status = $null
$needPython = ($null -eq $py)
$needPip = $false
$todo = @()
if ($py) {
  $status = Get-PackageStatus $py
  $needPip = -not $status.Pip
  $todo = @($status.Rows | Where-Object { $_.Status -ne "ok" })
}

if ((-not $needPython) -and (-not $needPip) -and ($todo.Count -eq 0)) {
  # 检测后发现全部就绪
}


Write-Host ""
Write-Host "=============================================================="
Write-Host " 检测结果"
Write-Host "=============================================================="
if ($py) {
  if ($py.Source -eq "PATH") { $where = "在 PATH 中" } else { $where = "不在 PATH 中，找到位置：" + $py.Source }
  Write-Host (" Python：找到可用的 Python " + $py.Version + "（" + $where + "）")
  Write-Host ("         " + ($py.Exe + " " + ($py.Pre -join " ")).Trim())
  if ($py.Source -ne "PATH") { Write-Host "         直接使用这个已安装的 Python，不另外下载 Python。" }
} else {
  Write-Host " Python：没有找到可用的 Python 3.10 或更高版本（包括没加 PATH 的安装）。"
  foreach ($b in @($all | Where-Object { -not $_.Usable })) {
    Write-Host ("         发现但不能使用：" + $b.Exe + "（" + $b.Version + "，" + $b.Why + "）")
  }
}
Write-Host ""

$plan = @()
if ($needPython) {
  $plan += [pscustomobject]@{ Kind = "python"; Name = $Manifest.python.file; Reason = "未找到可用的 Python"; Size = (Fmt-Size $Manifest.python.size); Status = "missing" }
}
if ($py -and $needPip) {
  $plan += [pscustomobject]@{ Kind = "pip"; Name = "pip"; Reason = "未找到（先用自带修复，不行再下载 get-pip.py）"; Size = ("0 或 " + (Fmt-Size $Manifest.getpip.size)); Status = "missing" }
}
if ($needPython) {
  foreach ($t in $Manifest.tops) {
    $f = $Manifest.packages.($t.dist).files
    $plan += [pscustomobject]@{ Kind = "pkg"; Name = $t.spec; Reason = "未找到（装好 Python 后安装）"; Size = (Fmt-RangeSizes $f); Spec = $t.spec; Dist = $t.dist; Status = "missing"; Desc = $t.desc }
  }
} else {
  foreach ($r in $todo) {
    $f = $Manifest.packages.($r.Dist).files
    $reason = switch ($r.Status) {
      "upgrade" { "需升级（现有 " + $r.Version + "，要求 " + $r.Min + " 以上）" }
      "broken"  { "已安装 " + $r.Version + " 但无法加载，需重装" }
      default   { "未找到" }
    }
    $plan += [pscustomobject]@{ Kind = "pkg"; Name = $r.Spec; Reason = $reason; Size = (Fmt-RangeSizes $f); Spec = $r.Spec; Dist = $r.Dist; Status = $r.Status; Desc = $r.Desc }
  }
  $okRows = @($status.Rows | Where-Object { $_.Status -eq "ok" })
  if ($okRows.Count -gt 0) {
    Write-Host (" 已满足、不需要下载的组件：" + (($okRows | ForEach-Object { ($_.Spec + " " + $_.Version).Trim() }) -join "，"))
    Write-Host ""
  }
}

if ($plan.Count -eq 0) {
  Write-Host " 检测完成：没有缺少或需要升级的内容。"
  if ($py) { Start-App $py }
}

Write-Host " 没有找到的、或需要升级的项目："
Write-Host ""
$i = 1
Write-Host (" " + (Pad "序号" 5) + (Pad "项目" 28) + (Pad "检测情况" 46) + "文件大小（本身）")
Write-Host (" " + ("-" * 100))
foreach ($p in $plan) {
  Write-Host (" " + (Pad "$i" 5) + (Pad $p.Name 28) + (Pad $p.Reason 46) + $p.Size)
  $i++
}
Write-Host ""
Write-Host " 组件的大小只算它自己的文件，安装时还会下载它缺少的依赖文件（见上面的清单）。已安装的依赖不会重复下载。"
Write-Host ""

if (-not (Ask-YesNo "是否同意下载并安装以上项目？（输入 Y 同意，输入 N 退出）")) {
  Write-Host ""
  Write-Host "已取消。没有下载或安装任何内容。"
  Pause-End
  exit 1
}

Write-Host ""
Write-Host "开始逐个下载和安装..."
$n = $plan.Count
$k = 0
foreach ($p in $plan) {
  $k++
  Write-Host ""
  Write-Host ("[{0}/{1}] {2}" -f $k, $n, $p.Name)
  if ($p.Kind -eq "python") {
    if (-not $IsWin) { Write-Host "[测试] 非 Windows，不执行 Python 安装。"; break }
    if (-not (Install-PrivatePython)) {
      Write-Host "[错误] Python 安装失败。请检查网络后再次双击 start.bat。"
      Pause-End; exit 1
    }
    $py = Test-Candidate $PrivatePy @() "本程序文件夹 runtime\python"
    if (-not $py -or -not $py.Usable) {
      Write-Host "[错误] 安装后的 Python 无法正常使用，或缺少 tkinter。"
      Pause-End; exit 1
    }
    Write-Host (" 完成：Python " + $py.Version)
    if (-not (Ensure-Pip $py)) { Write-Host "[错误] pip 不可用。"; Pause-End; exit 1 }
    continue
  }
  if (-not $py) { Write-Host "[错误] 没有可用的 Python。"; Pause-End; exit 1 }
  if ($p.Kind -eq "pip") {
    if (-not (Ensure-Pip $py)) { Write-Host "[错误] pip 安装失败。请检查网络后再次双击 start.bat。"; Pause-End; exit 1 }
    Write-Host " 完成：pip"
    continue
  }
  if (-not (Ensure-Pip $py)) { Write-Host "[错误] pip 不可用，无法安装组件。"; Pause-End; exit 1 }
  Write-Host (" 正在下载并安装 " + $p.Spec + "（" + $p.Desc + "）...")
  $extra = @()
  if ($p.Status -eq "upgrade" -or $p.Status -eq "broken") { $extra = @("--upgrade") }
  & $py.Exe @(@($py.Pre) + @("-m", "pip", "install", "--disable-pip-version-check") + $extra + @([string]$p.Spec))
  if ($LASTEXITCODE -ne 0) {
    Write-Host ("[错误] " + $p.Spec + " 安装失败。请检查网络后再次双击 start.bat。")
    Pause-End; exit 1
  }
  Write-Host (" 完成：" + $p.Spec)
}

Write-Host ""
if (-not $py) { Write-Host "[错误] 没有可用的 Python。"; Pause-End; exit 1 }
$check = Get-PackageStatus $py
$left = @($check.Rows | Where-Object { $_.Status -ne "ok" })
if ($left.Count -gt 0) {
  if ($check.Error) { Write-Host ("[诊断] " + $check.Error) }
  Write-Host ("[错误] 以下组件安装后仍不可用：" + (($left | ForEach-Object { $_.Spec }) -join "，"))
  Pause-End; exit 1
}
if ((Invoke-Py $py.Exe (@($py.Pre) + @("-c", "import tkinter"))).Code -ne 0) {
  Write-Host "[错误] 当前 Python 没有图形界面组件 tkinter。"
  Pause-End; exit 1
}
Write-Host "全部安装完成，正在启动会议语音助手..."
Start-App $py
