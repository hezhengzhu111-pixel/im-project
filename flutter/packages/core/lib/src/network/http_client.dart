import 'package:im_core/core.dart';

/// Abstract port for HTTP client operations.
///
/// Platform-specific implementations should implement this interface
/// to handle HTTP requests with proper authentication and error handling.
abstract class HttpClientPort {
  /// The base URL for this HTTP client (e.g. `http://localhost:8082`).
  String get baseUrl;

  /// Notify the HTTP client of a new auth token (after login/refresh).
  /// Platform implementations should cache this for synchronous header injection.
  void setAuthToken(String? token) {}

  Future<ApiResponse<T>> get<T>(
    String path, {
    Map<String, dynamic>? queryParameters,
    required T Function(Map<String, dynamic>) fromJson,
  });

  Future<ApiResponse<T>> post<T>(
    String path, {
    dynamic body,
    required T Function(Map<String, dynamic>) fromJson,
  });

  Future<ApiResponse<T>> put<T>(
    String path, {
    dynamic body,
    required T Function(Map<String, dynamic>) fromJson,
  });

  Future<ApiResponse<T>> delete<T>(
    String path, {
    dynamic body,
    Map<String, dynamic>? queryParameters,
    required T Function(Map<String, dynamic>) fromJson,
  });
}
