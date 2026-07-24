import 'package:flutter_test/flutter_test.dart';
import 'package:im_desktop/core/config/desktop_windows_config.dart';

void main() {
  const valid = DesktopWindowsConfig(
    appName: 'Acme Messenger',
    appUserModelId: 'Acme.Messenger.Desktop',
    toastActivatorGuid: '{0C0ADBEF-6A44-4B5D-A295-86F6C65AB92E}',
    uriScheme: 'acme-im',
    windowPolicyValue: 'tray-on-close',
    releaseBuild: true,
  );

  test('release Windows identity accepts complete production values', () {
    expect(valid.validate(), isNull);
    expect(valid.notificationsConfigured, isTrue);
    expect(valid.singleInstanceId, isNotEmpty);
    expect(valid.windowPolicy, DesktopWindowPolicy.trayOnClose);
  });

  test('release Windows identity fails closed when Toast identity is absent',
      () {
    const config = DesktopWindowsConfig(
      appName: '',
      appUserModelId: '',
      toastActivatorGuid: '',
      uriScheme: 'im',
      windowPolicyValue: 'exit',
      releaseBuild: true,
    );

    expect(config.validate(), isNotNull);
  });

  test('development may explicitly disable Windows Toast', () {
    const config = DesktopWindowsConfig(
      appName: '',
      appUserModelId: '',
      toastActivatorGuid: '',
      uriScheme: 'im',
      windowPolicyValue: 'tray-on-close-and-minimize',
      releaseBuild: false,
    );

    expect(config.validate(), isNull);
    expect(config.notificationsConfigured, isFalse);
    expect(config.windowPolicy!.hideOnMinimize, isTrue);
  });

  test('unknown window policy fails closed', () {
    const config = DesktopWindowsConfig(
      appName: 'Acme Messenger',
      appUserModelId: 'Acme.Messenger.Desktop',
      toastActivatorGuid: '{0C0ADBEF-6A44-4B5D-A295-86F6C65AB92E}',
      uriScheme: 'acme-im',
      windowPolicyValue: 'ask-user',
      releaseBuild: true,
    );

    expect(config.validate(), contains('窗口策略'));
  });
}
