import 'package:flutter_test/flutter_test.dart';
import 'package:im_desktop/core/config/desktop_endpoint_config.dart';

void main() {
  test('release accepts explicit HTTPS and WSS endpoints', () {
    const config = DesktopEndpointConfig(
      environment: 'sit',
      apiBaseUrl: 'https://api.sit.acme.internal',
      wsBaseUrl: 'wss://ws.sit.acme.internal',
      endpointId: 'sit-primary',
      releaseBuild: true,
    );

    expect(config.validate(), isNull);
  });

  test('release rejects localhost and cleartext endpoints', () {
    const localhost = DesktopEndpointConfig(
      environment: 'prod',
      apiBaseUrl: 'https://127.0.0.1:8082',
      wsBaseUrl: 'wss://chat.acme.internal',
      endpointId: 'prod-primary',
      releaseBuild: true,
    );
    const cleartext = DesktopEndpointConfig(
      environment: 'prod',
      apiBaseUrl: 'http://api.acme.internal',
      wsBaseUrl: 'ws://chat.acme.internal',
      endpointId: 'prod-primary',
      releaseBuild: true,
    );

    expect(localhost.validate(), contains('回环'));
    expect(cleartext.validate(), contains('HTTPS'));
  });

  test('debug permits explicit local development endpoints', () {
    const config = DesktopEndpointConfig(
      environment: 'local',
      apiBaseUrl: 'http://127.0.0.1:8082',
      wsBaseUrl: 'ws://127.0.0.1:8082',
      endpointId: 'local-loopback',
      releaseBuild: false,
    );

    expect(config.validate(), isNull);
  });
}
