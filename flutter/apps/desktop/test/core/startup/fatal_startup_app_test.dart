import 'package:flutter/material.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:im_desktop/core/startup/fatal_startup_app.dart';

void main() {
  group('FatalStartupApp', () {
    testWidgets('displays rust bridge init failure message', (tester) async {
      await tester.pumpWidget(const FatalStartupApp(
        title: '客户端启动失败',
        message:
            'Rust Bridge 初始化失败。请检查安装包是否完整，或重新安装本客户端。',
      ));

      expect(find.text('客户端启动失败'), findsOneWidget);
      expect(
        find.text(
            'Rust Bridge 初始化失败。请检查安装包是否完整，或重新安装本客户端。'),
        findsOneWidget,
      );
    });

    testWidgets('does not expose stack trace or raw exception', (tester) async {
      await tester.pumpWidget(const FatalStartupApp(
        title: '客户端启动失败',
        message: 'Rust Bridge 初始化失败。',
      ));

      // No heavy technical details like "#0" or "Exception:" should leak.
      expect(find.textContaining('#0'), findsNothing);
      expect(find.textContaining('Exception:'), findsNothing);
    });

    testWidgets('offers retry, diagnostics export, and repair guidance',
        (tester) async {
      var retryCalls = 0;
      var exportCalls = 0;
      await tester.pumpWidget(FatalStartupApp(
        title: '客户端启动失败',
        message: '组件初始化失败。',
        onRetry: () async => retryCalls++,
        onExportDiagnostics: () async {
          exportCalls++;
          return 'client-startup-diagnostics.json';
        },
      ));

      expect(find.text('安装修复'), findsOneWidget);
      await tester.tap(find.byKey(const ValueKey('startup-retry')));
      await tester.pumpAndSettle();
      await tester.tap(
        find.byKey(const ValueKey('startup-export-diagnostics')),
      );
      await tester.pumpAndSettle();

      expect(retryCalls, 1);
      expect(exportCalls, 1);
      expect(
        find.text('诊断已导出：client-startup-diagnostics.json'),
        findsOneWidget,
      );
    });
  });
}
