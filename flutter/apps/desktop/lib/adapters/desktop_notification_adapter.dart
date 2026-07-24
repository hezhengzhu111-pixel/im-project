import 'package:flutter_local_notifications/flutter_local_notifications.dart';
import 'package:im_core/core.dart';
import '../core/config/desktop_windows_config.dart';

class DesktopNotificationAdapter implements NotificationPort {
  DesktopNotificationAdapter({
    required DesktopWindowsConfig config,
    required void Function(String? payload) onPayload,
    FlutterLocalNotificationsPlugin? notifications,
  })  : _config = config,
        _onPayload = onPayload,
        _notifications = notifications ?? FlutterLocalNotificationsPlugin();

  final DesktopWindowsConfig _config;
  final void Function(String? payload) _onPayload;
  final FlutterLocalNotificationsPlugin _notifications;
  bool _initialized = false;

  @override
  Future<Result<bool>> requestPermission() async {
    try {
      return Success(await initialize());
    } catch (_) {
      return Failure(UnknownError('windows_notification_init_failed'));
    }
  }

  @override
  Future<Result<void>> showNotification({
    required String title,
    String? body,
    String? payload,
  }) async {
    try {
      if (!await initialize()) {
        return Failure(UnknownError('windows_notification_not_configured'));
      }

      const details = NotificationDetails(
        windows: WindowsNotificationDetails(),
      );

      await _notifications.show(
        id: DateTime.now().millisecondsSinceEpoch ~/ 1000,
        title: title,
        body: body,
        notificationDetails: details,
        payload: payload,
      );

      return const Success(null);
    } catch (_) {
      return Failure(UnknownError('notification_failed'));
    }
  }

  Future<bool> initialize() async {
    if (_initialized) return true;
    if (!_config.notificationsConfigured) return false;
    final settings = InitializationSettings(
      windows: WindowsInitializationSettings(
        appName: _config.appName,
        appUserModelId: _config.appUserModelId,
        guid: _config.toastActivatorGuid,
      ),
    );
    return _initialized = await _notifications.initialize(
          settings: settings,
          onDidReceiveNotificationResponse: (response) {
            _onPayload(response.payload);
          },
        ) ??
        false;
  }
}
