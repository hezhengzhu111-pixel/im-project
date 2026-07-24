import 'package:flutter_test/flutter_test.dart';
import 'package:im_desktop/core/startup/desktop_rust_bridge_startup.dart';

void main() {
  test('checks DLL, initializes bridge, and calls a real API self-test',
      () async {
    var initialized = false;
    var selfTestCalls = 0;
    final startup = DesktopRustBridgeStartup(
      initialize: () async => initialized = true,
      selfTest: (count) async {
        selfTestCalls++;
        expect(count, 1);
        return <String, Object?>{
          'bridge_api_version': 1,
          'public_bundle': <String, Object?>{
            'one_time_pre_keys': <Map<String, Object?>>[<String, Object?>{}],
          },
        };
      },
      requireDllCheck: true,
      executablePath: r'C:\Program Files\Acme\client.exe',
      fileExists: (path) => path.endsWith(r'\im_rust_bridge.dll'),
    );

    await startup.verify();

    expect(initialized, isTrue);
    expect(selfTestCalls, 1);
  });

  test('fails before loading when the packaged DLL is absent', () async {
    final startup = DesktopRustBridgeStartup(
      initialize: () async => fail('must not initialize'),
      selfTest: (_) async => <String, Object?>{},
      requireDllCheck: true,
      executablePath: r'C:\Program Files\Acme\client.exe',
      fileExists: (_) => false,
    );

    await expectLater(
      startup.verify(),
      throwsA(
        isA<DesktopRustBridgeStartupException>().having(
          (error) => error.code,
          'code',
          'bridge_dll_missing',
        ),
      ),
    );
  });

  test('rejects an ABI/API version mismatch', () async {
    final startup = DesktopRustBridgeStartup(
      initialize: () async {},
      selfTest: (_) async => <String, Object?>{
        'bridge_api_version': 2,
        'public_bundle': <String, Object?>{
          'one_time_pre_keys': <Map<String, Object?>>[],
        },
      },
      requireDllCheck: false,
    );

    await expectLater(
      startup.verify(),
      throwsA(
        isA<DesktopRustBridgeStartupException>().having(
          (error) => error.code,
          'code',
          'bridge_api_version_mismatch',
        ),
      ),
    );
  });
}
