import 'dart:convert';
import 'dart:io';

import 'package:flutter_test/flutter_test.dart';
import 'package:im_desktop/core/startup/desktop_startup_diagnostics.dart';

void main() {
  test('exports only allow-listed non-sensitive startup evidence', () async {
    final directory = await Directory.systemTemp.createTemp('im-diagnostics-');
    addTearDown(() => directory.delete(recursive: true));
    final diagnostics = DesktopStartupDiagnostics(
      environment: 'prod\ntoken=secret',
      endpointId: 'https://api.secret.invalid?token=secret',
      buildVersion: '1.2.3+45',
      buildCommit: 'a' * 40,
      bridgeApiVersion: 1,
      directoryResolver: () async => directory,
      now: () => DateTime.utc(2026, 7, 23, 12, 34, 56),
    );

    final fileName = await diagnostics.export(
      failureCode: 'rust_bridge_init_failed',
    );
    final file = File('${directory.path}${Platform.pathSeparator}$fileName');
    final encoded = await file.readAsString();
    final payload = jsonDecode(encoded) as Map<String, dynamic>;

    expect(fileName, 'client-startup-diagnostics-20260723T123456.json');
    expect(payload['failureCode'], 'rust_bridge_init_failed');
    expect(payload['environment'], 'unknown');
    expect(payload['endpointId'], 'unconfigured');
    expect(payload['buildCommit'], 'a' * 40);
    expect(encoded, isNot(contains('https://')));
    expect(encoded, isNot(contains('secret')));
    expect(encoded, isNot(contains('token')));
    expect(encoded, isNot(contains('#0')));
  });

  test('rejects caller-controlled diagnostic failure codes', () async {
    final diagnostics = DesktopStartupDiagnostics(
      environment: 'sit',
      endpointId: 'sit-primary',
      buildVersion: '1.0.0',
      buildCommit: 'b' * 40,
      bridgeApiVersion: 1,
      directoryResolver: () async => Directory.systemTemp,
    );

    await expectLater(
      diagnostics.export(failureCode: '../raw-exception'),
      throwsFormatException,
    );
  });
}
