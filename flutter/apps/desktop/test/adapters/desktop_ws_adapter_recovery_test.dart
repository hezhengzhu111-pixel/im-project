import 'package:flutter_test/flutter_test.dart';
import 'package:im_desktop/adapters/desktop_ws_adapter.dart';

void main() {
  group('DesktopWsAdapter recovery', () {
    test('reconnect backoff is bounded but attempts are not capped', () {
      expect(
        DesktopWsAdapter.reconnectDelay(0, jitterUnit: 0),
        const Duration(seconds: 1),
      );
      expect(
        DesktopWsAdapter.reconnectDelay(6, jitterUnit: 0),
        const Duration(seconds: 60),
      );
      expect(
        DesktopWsAdapter.reconnectDelay(10000, jitterUnit: 1),
        const Duration(seconds: 75),
      );
    });

    test('disconnected sends fail visibly instead of being discarded', () {
      final adapter = DesktopWsAdapter(
        ticketUrl: '/api/auth/ws-ticket',
        wsBaseUrl: 'wss://im.test/ws',
      );

      expect(
        () => adapter.send({'type': 'MESSAGE'}),
        throwsA(isA<StateError>()),
      );
      adapter.dispose();
    });
  });
}
