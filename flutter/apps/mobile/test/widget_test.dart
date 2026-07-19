import 'dart:async';

import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:im_core/core.dart';
import 'package:im_mobile/app.dart';
import 'package:im_mobile/core/di/platform_providers.dart';
import 'package:im_shared_features/auth.dart';

// ---------------------------------------------------------------------------
// Minimal mock implementations for platform ports
// ---------------------------------------------------------------------------

class _MockHttpClientPort implements HttpClientPort {
  @override
  String get baseUrl => 'https://im.test';

  @override
  void setAuthToken(String? token) {}

  @override
  Future<ApiResponse<T>> get<T>(
    String path, {
    Map<String, dynamic>? queryParameters,
    required T Function(Map<String, dynamic>) fromJson,
  }) async =>
      throw UnimplementedError('mock');

  @override
  Future<ApiResponse<T>> post<T>(
    String path, {
    dynamic body,
    required T Function(Map<String, dynamic>) fromJson,
  }) async =>
      throw UnimplementedError('mock');

  @override
  Future<ApiResponse<T>> put<T>(
    String path, {
    dynamic body,
    required T Function(Map<String, dynamic>) fromJson,
  }) async =>
      throw UnimplementedError('mock');

  @override
  Future<ApiResponse<T>> delete<T>(
    String path, {
    dynamic body,
    Map<String, dynamic>? queryParameters,
    required T Function(Map<String, dynamic>) fromJson,
  }) async =>
      throw UnimplementedError('mock');
}

class _MockSecureStoragePort implements SecureStoragePort {
  final _values = <String, String>{};

  @override
  Future<String?> read(String key) async => _values[key];

  @override
  Future<void> write(String key, String value) async {
    _values[key] = value;
  }

  @override
  Future<void> delete(String key) async {
    _values.remove(key);
  }

  @override
  Future<void> deleteAll() async {
    _values.clear();
  }

  @override
  Future<bool> containsKey(String key) async => _values.containsKey(key);
}

class _MockWsClientPort implements WsClientPort {
  @override
  Stream<WsEvent> get events => const Stream.empty();

  @override
  Stream<WsConnectionState> get connectionState =>
      Stream.value(WsConnectionState.disconnected);

  @override
  bool get isConnected => false;

  @override
  String get wsBaseUrl => '';

  @override
  Future<void> connect(String url) async {}

  @override
  Future<void> disconnect() async {}

  @override
  Future<void> reconnect() async {}

  @override
  void send(Map<String, dynamic> message) {}

  @override
  void dispose() {}
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

void main() {
  testWidgets('App should render login page when not authenticated',
      (WidgetTester tester) async {
    await tester.pumpWidget(
      ProviderScope(
        overrides: [
          secureStorageProvider.overrideWithValue(_MockSecureStoragePort()),
          httpClientProvider.overrideWithValue(_MockHttpClientPort()),
          wsClientProvider.overrideWithValue(_MockWsClientPort()),
          analyticsProvider.overrideWithValue(NoopAnalyticsPort()),
        ],
        child: const App(),
      ),
    );
    await tester.pumpAndSettle();

    // App should render and navigate to the login page
    expect(find.byType(App), findsOneWidget);
    expect(find.byType(LoginPage), findsOneWidget);
  });
}
