param(
    [string]$EvidenceRoot = "C:\Jim\zhishixingqiu\output\ui-test-evidence\2026-07-30-uninstall-auth-lifecycle"
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$Python = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$Iscc = Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"
$TestAppName = "星球转发助手生命周期测试"
$TestAppId = "{{B924D91B-AE95-446A-8F75-B8C4EB91D531}"
$TestDataName = "XingqiuForwarderLifecycleTest"
$TestConfigName = "星球转发助手群配置-生命周期测试"
$TestMutex = "Local\XingqiuForwarderDesktopLifecycleTest"
$TestShutdownEvent = "Local\XingqiuForwarderShutdownLifecycleTest"
$TestTaskPrefix = "XingqiuForwarderLifecycleTest"
$InstallDir = Join-Path $env:LOCALAPPDATA "Programs\XingqiuForwarderLifecycleTest"
$DataDir = Join-Path $env:LOCALAPPDATA $TestDataName
$ConfigDir = Join-Path ([Environment]::GetFolderPath("MyDocuments")) $TestConfigName
$Setup = Join-Path $ProjectRoot "release\xingqiu-forwarder-lifecycle-test-setup.exe"
$AppExe = Join-Path $InstallDir "星球转发助手.exe"
$Uninstaller = Join-Path $InstallDir "unins000.exe"
$FakeCli = Join-Path $EvidenceRoot "fake-zsxq-cli-$PID.exe"
$LogoutMarker = Join-Path $EvidenceRoot "fake-zsxq-logout-$PID.txt"
$ResultFile = Join-Path $EvidenceRoot "lifecycle-result.txt"

New-Item -ItemType Directory -Force -Path $EvidenceRoot | Out-Null
foreach ($path in @($InstallDir, $DataDir, $ConfigDir)) {
    if (Test-Path -LiteralPath $path) {
        throw "隔离生命周期目录已存在，请先确认并清理后重试：$path"
    }
}
if (-not (Test-Path -LiteralPath $Python)) { throw "Python not found: $Python" }
if (-not (Test-Path -LiteralPath $Iscc)) { throw "ISCC not found: $Iscc" }

$fakeCliSource = @"
using System;
using System.IO;
public static class FakeZsxqCliLifecycle {
    public static int Main(string[] args) {
        string joined = String.Join(" ", args);
        if (joined == "auth status --json") {
            Console.WriteLine("{\"success\":true,\"data\":{\"loggedIn\":true,\"userId\":\"lifecycle-user\",\"userName\":\"生命周期测试账号\"}}");
            return 0;
        }
        if (joined == "auth logout") {
            File.AppendAllText(Environment.GetEnvironmentVariable("XINGQIU_FORWARDER_FAKE_CLI_MARKER"), "logout" + Environment.NewLine);
            return 0;
        }
        Console.Error.WriteLine("unsupported fake command: " + joined);
        return 2;
    }
}
"@
Add-Type -TypeDefinition $fakeCliSource -Language CSharp -OutputAssembly $FakeCli -OutputType ConsoleApplication

$compileArgs = @(
    "/Qp",
    "/DMyAppName=$TestAppName",
    "/DMyAppPublisher=$TestAppName",
    "/DMyAppId=$TestAppId",
    "/DMyOutputBaseFilename=xingqiu-forwarder-lifecycle-test-setup",
    "/DMyAppMutex=$TestMutex",
    "/DMyShutdownEvent=$TestShutdownEvent",
    "/DMyDataDirName=$TestDataName",
    "/DMyConfigDirName=$TestConfigName",
    "/DMyCompression=none",
    "/DMySolidCompression=no",
    (Join-Path $ProjectRoot "installer\xingqiu-forwarder.iss")
)
& $Iscc @compileArgs
if ($LASTEXITCODE -ne 0) { throw "隔离测试安装器编译失败：$LASTEXITCODE" }

$install = Start-Process -FilePath $Setup -ArgumentList @(
    "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/DIR=$InstallDir", "/TASKS=", "/NOICONS"
) -Wait -PassThru
if ($install.ExitCode -ne 0) { throw "首次隔离安装失败：$($install.ExitCode)" }
if (-not (Test-Path -LiteralPath $AppExe)) { throw "首次安装后主程序不存在" }

$env:XINGQIU_FORWARDER_DATA_DIR = $DataDir
$env:XINGQIU_FORWARDER_TARGET_GROUP_CONFIG_DIR = $ConfigDir
$env:XINGQIU_FORWARDER_INSTANCE_MUTEX = $TestMutex
$env:XINGQIU_FORWARDER_SHUTDOWN_EVENT = $TestShutdownEvent
$env:XINGQIU_FORWARDER_TASK_PREFIX = $TestTaskPrefix
$env:XINGQIU_FORWARDER_ZSXQ_CLI = $FakeCli
$env:XINGQIU_FORWARDER_FAKE_CLI_MARKER = $LogoutMarker

& $Python -c "from xingqiu_forwarder.paths import AppPaths; from xingqiu_forwarder.security import WindowsDpapiProtector; from xingqiu_forwarder.storage import Storage; s=Storage(AppPaths.discover().database, WindowsDpapiProtector()); s.set_setting('onboarding_accepted', True); s.set_setting('onboarding_version', 2); s.set_setting('monitor_enabled', False)"
if ($LASTEXITCODE -ne 0) { throw "测试状态初始化失败" }
New-Item -ItemType Directory -Force -Path $ConfigDir | Out-Null
Set-Content -LiteralPath (Join-Path $ConfigDir "sentinel.txt") -Value "lifecycle" -Encoding UTF8

$runningApp = Start-Process -FilePath $AppExe -WorkingDirectory $InstallDir -PassThru
$deadline = (Get-Date).AddSeconds(20)
while ((Get-Date) -lt $deadline) {
    $runningApp.Refresh()
    if ($runningApp.HasExited) { break }
    if ($runningApp.MainWindowHandle -ne 0) { break }
    Start-Sleep -Milliseconds 200
}
if ($runningApp.HasExited) { throw "测试程序未保持运行，退出码：$($runningApp.ExitCode)" }
if ($runningApp.MainWindowHandle -eq 0) { throw "测试程序主窗口没有在时限内就绪" }

$uninstall = Start-Process -FilePath $Uninstaller -ArgumentList @(
    "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLEARDATA"
) -Wait -PassThru
if ($uninstall.ExitCode -ne 0) { throw "运行中卸载失败：$($uninstall.ExitCode)" }
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Date) -lt $deadline) {
    $runningApp.Refresh()
    if ($runningApp.HasExited -and
        -not (Test-Path -LiteralPath $InstallDir) -and
        -not (Test-Path -LiteralPath $DataDir) -and
        -not (Test-Path -LiteralPath $ConfigDir)) { break }
    Start-Sleep -Milliseconds 200
}
$runningApp.Refresh()
if (-not $runningApp.HasExited) { throw "卸载器没有关闭正在运行的程序" }
if (Test-Path -LiteralPath $InstallDir) { throw "卸载后安装目录仍然存在" }
if (Test-Path -LiteralPath $DataDir) { throw "选择清除数据后 LocalAppData 状态仍然存在" }
if (Test-Path -LiteralPath $ConfigDir) { throw "选择清除数据后文档配置仍然存在" }
if (-not (Test-Path -LiteralPath $LogoutMarker)) { throw "卸载没有调用知识星球官方凭据登出" }

$reinstall = Start-Process -FilePath $Setup -ArgumentList @(
    "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/DIR=$InstallDir", "/TASKS=", "/NOICONS"
) -Wait -PassThru
if ($reinstall.ExitCode -ne 0) { throw "隔离重装失败：$($reinstall.ExitCode)" }
if (Test-Path -LiteralPath $DataDir) { throw "重装后、首次启动前不应恢复旧状态" }
if (Test-Path -LiteralPath $ConfigDir) { throw "重装后、首次启动前不应恢复旧群配置" }

$finalUninstall = Start-Process -FilePath (Join-Path $InstallDir "unins000.exe") -ArgumentList @(
    "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CLEARDATA"
) -Wait -PassThru
if ($finalUninstall.ExitCode -ne 0) { throw "隔离测试收尾卸载失败：$($finalUninstall.ExitCode)" }

@(
    "PASS running_app_closed_by_uninstaller",
    "PASS local_app_data_deleted",
    "PASS documents_config_deleted",
    "PASS official_cli_logout_called",
    "PASS reinstall_did_not_restore_old_state"
) | Set-Content -LiteralPath $ResultFile -Encoding UTF8
Get-Content -LiteralPath $ResultFile
