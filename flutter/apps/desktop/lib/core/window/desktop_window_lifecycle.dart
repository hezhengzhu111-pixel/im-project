import 'dart:async';

import 'package:app_badge_control_flutter/app_badge_control_flutter.dart';
import 'package:tray_manager/tray_manager.dart';
import 'package:window_manager/window_manager.dart';

import '../config/desktop_windows_config.dart';

abstract interface class DesktopWindowLifecyclePort {
  Future<void> showAndFocus();
  Future<void> updateUnreadCount(int count);
  Future<void> dispose();
}

abstract interface class DesktopWindowEvents {
  Future<void> onCloseRequested();
  Future<void> onMinimized();
}

abstract interface class DesktopTrayEvents {
  Future<void> onShowRequested();
  Future<void> onExitRequested();
}

abstract interface class DesktopWindowHost {
  Future<void> initialize(DesktopWindowEvents events);
  Future<void> setPreventClose({required bool preventClose});
  Future<bool> isPreventClose();
  Future<bool> isMinimized();
  Future<void> restore();
  Future<void> show();
  Future<void> focus();
  Future<void> hide();
  Future<void> destroy();
  Future<void> dispose();
}

abstract interface class DesktopTrayHost {
  Future<void> initialize({
    required DesktopTrayEvents events,
    required String iconAsset,
    required String tooltip,
  });
  Future<void> updateTooltip(String tooltip);
  Future<void> dispose();
}

abstract interface class DesktopBadgeHost {
  Future<void> setCount(int count);
  Future<void> clear();
}

typedef DesktopWindowErrorHandler = void Function(
  String code,
  Object error,
  StackTrace stackTrace,
);

class DesktopWindowLifecycleController
    implements
        DesktopWindowLifecyclePort,
        DesktopWindowEvents,
        DesktopTrayEvents {
  DesktopWindowLifecycleController({
    required this.appName,
    required this.policy,
    required DesktopWindowErrorHandler onError,
    DesktopWindowHost? windowHost,
    DesktopTrayHost? trayHost,
    DesktopBadgeHost? badgeHost,
    this.trayIconAsset = 'windows/runner/resources/app_icon.ico',
  })  : _onError = onError,
        _windowHost = windowHost ?? WindowManagerHost(),
        _trayHost = trayHost ?? TrayManagerHost(),
        _badgeHost = badgeHost ?? AppBadgeHost();

  final String appName;
  final DesktopWindowPolicy policy;
  final String trayIconAsset;
  final DesktopWindowErrorHandler _onError;
  final DesktopWindowHost _windowHost;
  final DesktopTrayHost _trayHost;
  final DesktopBadgeHost _badgeHost;
  bool _initialized = false;
  bool _exiting = false;
  int _unreadCount = 0;

  Future<void> initialize() async {
    if (_initialized) return;
    await _windowHost.initialize(this);
    await _windowHost.setPreventClose(preventClose: policy.usesTray);
    if (policy.usesTray) {
      await _trayHost.initialize(
        events: this,
        iconAsset: trayIconAsset,
        tooltip: appName,
      );
    }
    _initialized = true;
  }

  @override
  Future<void> onCloseRequested() async {
    if (_exiting) return;
    if (!policy.usesTray || !await _windowHost.isPreventClose()) {
      await onExitRequested();
      return;
    }
    await _windowHost.hide();
  }

  @override
  Future<void> onMinimized() async {
    if (!_exiting && policy.hideOnMinimize) {
      await _windowHost.hide();
    }
  }

  @override
  Future<void> onShowRequested() => showAndFocus();

  @override
  Future<void> showAndFocus() async {
    if (_exiting) return;
    if (await _windowHost.isMinimized()) {
      await _windowHost.restore();
    }
    await _windowHost.show();
    await _windowHost.focus();
  }

  @override
  Future<void> onExitRequested() async {
    if (_exiting) return;
    _exiting = true;
    await _windowHost.setPreventClose(preventClose: false);
    await _clearBadgeSafely();
    if (policy.usesTray) await _trayHost.dispose();
    await _windowHost.destroy();
  }

  @override
  Future<void> updateUnreadCount(int count) async {
    final normalized = count.clamp(0, 9999);
    if (normalized == _unreadCount) return;
    _unreadCount = normalized;
    try {
      if (normalized == 0) {
        await _badgeHost.clear();
      } else {
        await _badgeHost.setCount(normalized);
      }
      if (policy.usesTray) {
        await _trayHost.updateTooltip(
          normalized == 0 ? appName : '$appName · $normalized 条未读',
        );
      }
    } catch (error, stackTrace) {
      _onError('windows_unread_badge_failed', error, stackTrace);
    }
  }

  Future<void> _clearBadgeSafely() async {
    try {
      await _badgeHost.clear();
    } catch (error, stackTrace) {
      _onError('windows_unread_badge_clear_failed', error, stackTrace);
    }
  }

  @override
  Future<void> dispose() async {
    await _clearBadgeSafely();
    if (policy.usesTray) await _trayHost.dispose();
    await _windowHost.dispose();
    _initialized = false;
  }
}

class WindowManagerHost implements DesktopWindowHost {
  _WindowListenerBridge? _listener;

  @override
  Future<void> initialize(DesktopWindowEvents events) async {
    await windowManager.ensureInitialized();
    final listener = _WindowListenerBridge(events);
    _listener = listener;
    windowManager.addListener(listener);
  }

  @override
  Future<void> setPreventClose({required bool preventClose}) =>
      windowManager.setPreventClose(preventClose);

  @override
  Future<bool> isPreventClose() => windowManager.isPreventClose();

  @override
  Future<bool> isMinimized() => windowManager.isMinimized();

  @override
  Future<void> restore() => windowManager.restore();

  @override
  Future<void> show() => windowManager.show();

  @override
  Future<void> focus() => windowManager.focus();

  @override
  Future<void> hide() => windowManager.hide();

  @override
  Future<void> destroy() => windowManager.destroy();

  @override
  Future<void> dispose() async {
    final listener = _listener;
    if (listener != null) windowManager.removeListener(listener);
    _listener = null;
  }
}

class _WindowListenerBridge with WindowListener {
  _WindowListenerBridge(this.events);

  final DesktopWindowEvents events;

  @override
  void onWindowClose() => unawaited(events.onCloseRequested());

  @override
  void onWindowMinimize() => unawaited(events.onMinimized());
}

class TrayManagerHost implements DesktopTrayHost {
  _TrayListenerBridge? _listener;

  @override
  Future<void> initialize({
    required DesktopTrayEvents events,
    required String iconAsset,
    required String tooltip,
  }) async {
    final listener = _TrayListenerBridge(events);
    _listener = listener;
    trayManager.addListener(listener);
    await trayManager.setIcon(iconAsset);
    await trayManager.setToolTip(tooltip);
    await trayManager.setContextMenu(
      Menu(
        items: [
          MenuItem(key: 'show_window', label: '打开'),
          MenuItem.separator(),
          MenuItem(key: 'exit_app', label: '退出'),
        ],
      ),
    );
  }

  @override
  Future<void> updateTooltip(String tooltip) =>
      trayManager.setToolTip(tooltip);

  @override
  Future<void> dispose() async {
    final listener = _listener;
    if (listener != null) trayManager.removeListener(listener);
    _listener = null;
    await trayManager.destroy();
  }
}

class _TrayListenerBridge with TrayListener {
  _TrayListenerBridge(this.events);

  final DesktopTrayEvents events;

  @override
  void onTrayIconMouseDown() => unawaited(events.onShowRequested());

  @override
  void onTrayMenuItemClick(MenuItem menuItem) {
    switch (menuItem.key) {
      case 'show_window':
        unawaited(events.onShowRequested());
        return;
      case 'exit_app':
        unawaited(events.onExitRequested());
        return;
    }
  }
}

class AppBadgeHost implements DesktopBadgeHost {
  @override
  Future<void> setCount(int count) async {
    await AppBadgeControlFlutter.updateBadgeCount(count);
  }

  @override
  Future<void> clear() async {
    await AppBadgeControlFlutter.removeBadge();
  }
}
