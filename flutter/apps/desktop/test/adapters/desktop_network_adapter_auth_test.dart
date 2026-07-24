import 'dart:async';
import 'dart:convert';
import 'dart:typed_data';

import 'package:dio/dio.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:im_core/core.dart';
import 'package:im_desktop/adapters/desktop_network_adapter.dart';

class _MemorySecureStorage implements SecureStoragePort {
  _MemorySecureStorage([Map<String, String>? seed])
      : values = Map<String, String>.from(seed ?? const {});

  final Map<String, String> values;

  @override
  Future<bool> containsKey(String key) async => values.containsKey(key);

  @override
  Future<void> delete(String key) async => values.remove(key);

  @override
  Future<void> deleteAll() async => values.clear();

  @override
  Future<String?> read(String key) async => values[key];

  @override
  Future<void> write(String key, String value) async => values[key] = value;
}

class _RefreshAdapter implements HttpClientAdapter {
  _RefreshAdapter({this.failRefresh = false});

  final bool failRefresh;
  int refreshRequests = 0;
  int profileRequests = 0;

  @override
  Future<ResponseBody> fetch(
    RequestOptions options,
    Stream<Uint8List>? requestStream,
    Future<dynamic>? cancelFuture,
  ) async {
    if (options.path == AuthEndpoints.refresh) {
      refreshRequests++;
      await Future<void>.delayed(const Duration(milliseconds: 30));
      if (failRefresh) {
        return _jsonResponse(
          {'code': 401, 'message': 'Session expired'},
          401,
        );
      }
      return _jsonResponse(
        {
          'code': 200,
          'message': 'ok',
          'data': {
            'accessToken': 'refreshed-access',
            'refreshToken': 'refreshed-refresh',
          },
        },
        200,
      );
    }

    if (options.path == UserEndpoints.profile) {
      profileRequests++;
      if (options.headers['Authorization'] != 'Bearer refreshed-access') {
        return _jsonResponse(
          {'code': 401, 'message': 'Unauthorized'},
          401,
        );
      }
      return _jsonResponse(
        {
          'code': 200,
          'message': 'ok',
          'data': {'id': 'u1', 'username': 'alice'},
        },
        200,
      );
    }

    return _jsonResponse({'code': 404, 'message': 'Not found'}, 404);
  }

  ResponseBody _jsonResponse(Map<String, dynamic> body, int statusCode) {
    return ResponseBody.fromString(
      jsonEncode(body),
      statusCode,
      headers: {
        Headers.contentTypeHeader: ['application/json'],
      },
    );
  }

  @override
  void close({bool force = false}) {}
}

void main() {
  group('DesktopNetworkService authentication', () {
    test('coalesces concurrent 401 responses into one refresh', () async {
      final storage = _MemorySecureStorage({
        'access_token': 'expired-access',
        'refresh_token': 'valid-refresh',
      });
      final adapter = _RefreshAdapter();
      final client = DesktopNetworkService(
        baseUrl: 'https://im.test',
        secureStorage: storage,
        adapter: adapter,
      )..setAuthToken('expired-access');

      final responses = await Future.wait([
        client.get<Map<String, dynamic>>(
          UserEndpoints.profile,
          fromJson: (json) => json,
        ),
        client.get<Map<String, dynamic>>(
          UserEndpoints.profile,
          fromJson: (json) => json,
        ),
      ]);

      expect(adapter.refreshRequests, 1);
      expect(adapter.profileRequests, 4);
      expect(responses.map((response) => response.data['username']),
          everyElement('alice'));
      expect(storage.values['access_token'], 'refreshed-access');
      expect(storage.values['refresh_token'], 'refreshed-refresh');
    });

    test('clears tokens and invalidates auth when refresh fails', () async {
      final storage = _MemorySecureStorage({
        'access_token': 'expired-access',
        'refresh_token': 'expired-refresh',
      });
      final adapter = _RefreshAdapter(failRefresh: true);
      var authFailureCount = 0;
      final client = DesktopNetworkService(
        baseUrl: 'https://im.test',
        secureStorage: storage,
        adapter: adapter,
        onAuthFailure: () => authFailureCount++,
      )..setAuthToken('expired-access');

      await expectLater(
        () => client.get<Map<String, dynamic>>(
          UserEndpoints.profile,
          fromJson: (json) => json,
        ),
        throwsA(isA<DioException>()),
      );

      expect(adapter.refreshRequests, 1);
      expect(authFailureCount, 1);
      expect(storage.values, isEmpty);
    });
  });
}
