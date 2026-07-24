enum DesktopWindowPolicy {
  exit,
  trayOnClose,
  trayOnCloseAndMinimize;

  static DesktopWindowPolicy? parse(String value) {
    return switch (value) {
      'exit' => DesktopWindowPolicy.exit,
      'tray-on-close' => DesktopWindowPolicy.trayOnClose,
      'tray-on-close-and-minimize' =>
        DesktopWindowPolicy.trayOnCloseAndMinimize,
      _ => null,
    };
  }

  bool get usesTray => this != DesktopWindowPolicy.exit;
  bool get hideOnMinimize =>
      this == DesktopWindowPolicy.trayOnCloseAndMinimize;
}

class DesktopWindowsConfig {
  const DesktopWindowsConfig({
    required this.appName,
    required this.appUserModelId,
    required this.toastActivatorGuid,
    required this.uriScheme,
    required this.windowPolicyValue,
    required this.releaseBuild,
  });

  factory DesktopWindowsConfig.fromEnvironment({required bool releaseBuild}) {
    const configuredWindowPolicy = String.fromEnvironment('WINDOW_POLICY');
    return DesktopWindowsConfig(
      appName: const String.fromEnvironment('WINDOWS_APP_NAME'),
      appUserModelId: const String.fromEnvironment('WINDOWS_AUMID'),
      toastActivatorGuid:
          const String.fromEnvironment('WINDOWS_TOAST_GUID'),
      uriScheme: const String.fromEnvironment(
        'APP_URI_SCHEME',
        defaultValue: 'im',
      ),
      windowPolicyValue: configuredWindowPolicy.isEmpty && !releaseBuild
          ? 'tray-on-close'
          : configuredWindowPolicy,
      releaseBuild: releaseBuild,
    );
  }

  final String appName;
  final String appUserModelId;
  final String toastActivatorGuid;
  final String uriScheme;
  final String windowPolicyValue;
  final bool releaseBuild;

  DesktopWindowPolicy? get windowPolicy =>
      DesktopWindowPolicy.parse(windowPolicyValue);

  bool get notificationsConfigured =>
      appName.isNotEmpty &&
      appUserModelId.isNotEmpty &&
      toastActivatorGuid.isNotEmpty;

  String get singleInstanceId =>
      toastActivatorGuid.replaceAll(RegExp('[^A-Za-z0-9_-]'), '').toLowerCase();

  String? validate() {
    if (windowPolicy == null) {
      return 'Windows 窗口策略配置无效。';
    }
    if (!releaseBuild && !notificationsConfigured) return null;
    if (!notificationsConfigured) {
      return 'Windows 通知身份配置缺失。请联系管理员重新生成安装包。';
    }
    if (!RegExp(r'^[A-Za-z0-9][A-Za-z0-9._-]{2,127}$')
        .hasMatch(appUserModelId)) {
      return 'Windows AppUserModelID 配置无效。';
    }
    if (!RegExp(
      r'^\{?[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-5][0-9a-fA-F]{3}-'
      r'[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}\}?$',
    ).hasMatch(toastActivatorGuid)) {
      return 'Windows Toast 激活标识配置无效。';
    }
    if (!RegExp(r'^[a-z][a-z0-9+.-]{1,31}$').hasMatch(uriScheme)) {
      return '客户端深链协议配置无效。';
    }
    return null;
  }
}
