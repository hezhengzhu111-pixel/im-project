import 'package:flutter_test/flutter_test.dart';
import 'package:im_desktop/core/activation/desktop_activation_controller.dart';

void main() {
  late DesktopActivationController controller;

  setUp(() {
    controller = DesktopActivationController(uriScheme: 'acme-im');
  });

  tearDown(() => controller.dispose());

  test('maps protocol, route, and notification session payloads to chat', () {
    expect(
      controller.routeForPayload('acme-im://chat/private_u1_u2'),
      '/chat/private_u1_u2',
    );
    expect(
      controller.routeForPayload('/chat/group_team%207'),
      '/chat/group_team%207',
    );
    expect(controller.routeForPayload('session-9'), '/chat/session-9');
  });

  test('rejects foreign protocols and malformed payloads', () {
    expect(controller.routeForPayload('https://example.test/chat/1'), isNull);
    expect(controller.routeForPayload('acme-im://settings'), isNull);
    expect(controller.routeForPayload('/chat/'), isNull);
  });

  test('second instance arguments are forwarded and retained for cold auth',
      () async {
    final emitted = <String>[];
    final subscription = controller.routes.listen(emitted.add);

    controller.handleArguments(['--ignored', 'acme-im://chat/session-2']);
    await Future<void>.delayed(Duration.zero);

    expect(emitted, ['/chat/session-2']);
    expect(controller.takePendingRoute(), '/chat/session-2');
    expect(controller.takePendingRoute(), isNull);
    await subscription.cancel();
  });

  test('activation asks the existing native window to show and focus',
      () async {
    var activations = 0;
    final focusedController = DesktopActivationController(
      uriScheme: 'acme-im',
      onWindowActivate: () => activations++,
    );

    focusedController.handleNotificationPayload('session-3');

    expect(activations, 1);
    expect(focusedController.takePendingRoute(), '/chat/session-3');
    await focusedController.dispose();
  });
}
