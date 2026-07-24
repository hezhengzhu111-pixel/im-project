import 'package:flutter_test/flutter_test.dart';
import 'package:im_desktop/core/config/desktop_windows_config.dart';
import 'package:im_desktop/core/window/desktop_window_lifecycle.dart';

class _FakeWindowHost implements DesktopWindowHost {
  DesktopWindowEvents? events;
  bool preventClose = false;
  bool minimized = false;
  int hideCalls = 0;
  int showCalls = 0;
  int focusCalls = 0;
  int restoreCalls = 0;
  int destroyCalls = 0;

  @override
  Future<void> initialize(DesktopWindowEvents events) async {
    this.events = events;
  }

  @override
  Future<void> setPreventClose({required bool preventClose}) async =>
      this.preventClose = preventClose;

  @override
  Future<bool> isPreventClose() async => preventClose;

  @override
  Future<bool> isMinimized() async => minimized;

  @override
  Future<void> hide() async => hideCalls++;

  @override
  Future<void> show() async => showCalls++;

  @override
  Future<void> focus() async => focusCalls++;

  @override
  Future<void> restore() async {
    restoreCalls++;
    minimized = false;
  }

  @override
  Future<void> destroy() async => destroyCalls++;

  @override
  Future<void> dispose() async {}
}

class _FakeTrayHost implements DesktopTrayHost {
  DesktopTrayEvents? events;
  int initializeCalls = 0;
  int disposeCalls = 0;
  final tooltips = <String>[];

  @override
  Future<void> initialize({
    required DesktopTrayEvents events,
    required String iconAsset,
    required String tooltip,
  }) async {
    this.events = events;
    initializeCalls++;
    tooltips.add(tooltip);
  }

  @override
  Future<void> updateTooltip(String tooltip) async => tooltips.add(tooltip);

  @override
  Future<void> dispose() async => disposeCalls++;
}

class _FakeBadgeHost implements DesktopBadgeHost {
  final counts = <int>[];
  int clearCalls = 0;

  @override
  Future<void> setCount(int count) async => counts.add(count);

  @override
  Future<void> clear() async => clearCalls++;
}

void main() {
  late _FakeWindowHost window;
  late _FakeTrayHost tray;
  late _FakeBadgeHost badge;
  late List<String> errors;

  DesktopWindowLifecycleController create(DesktopWindowPolicy policy) {
    return DesktopWindowLifecycleController(
      appName: 'Acme Messenger',
      policy: policy,
      windowHost: window,
      trayHost: tray,
      badgeHost: badge,
      onError: (code, _, __) => errors.add(code),
    );
  }

  setUp(() {
    window = _FakeWindowHost();
    tray = _FakeTrayHost();
    badge = _FakeBadgeHost();
    errors = <String>[];
  });

  test('tray-on-close hides instead of terminating', () async {
    final controller = create(DesktopWindowPolicy.trayOnClose);
    await controller.initialize();

    await window.events!.onCloseRequested();

    expect(window.preventClose, isTrue);
    expect(window.hideCalls, 1);
    expect(window.destroyCalls, 0);
    expect(tray.initializeCalls, 1);
  });

  test('exit policy destroys the window and does not create tray', () async {
    final controller = create(DesktopWindowPolicy.exit);
    await controller.initialize();

    await window.events!.onCloseRequested();

    expect(window.destroyCalls, 1);
    expect(tray.initializeCalls, 0);
  });

  test('minimize policy hides and tray activation restores existing window',
      () async {
    final controller =
        create(DesktopWindowPolicy.trayOnCloseAndMinimize);
    await controller.initialize();
    window.minimized = true;

    await window.events!.onMinimized();
    await tray.events!.onShowRequested();

    expect(window.hideCalls, 1);
    expect(window.restoreCalls, 1);
    expect(window.showCalls, 1);
    expect(window.focusCalls, 1);
  });

  test('unread badge and privacy-safe tray count stay synchronized',
      () async {
    final controller = create(DesktopWindowPolicy.trayOnClose);
    await controller.initialize();

    await controller.updateUnreadCount(7);
    await controller.updateUnreadCount(0);

    expect(badge.counts, [7]);
    expect(badge.clearCalls, 1);
    expect(tray.tooltips, [
      'Acme Messenger',
      'Acme Messenger · 7 条未读',
      'Acme Messenger',
    ]);
    expect(errors, isEmpty);
  });
}
