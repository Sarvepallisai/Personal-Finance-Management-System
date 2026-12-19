class SecurityHeadersMiddleware:
    # Financial pages must not be kept in browser caches (for example after signing out
    # on a shared computer), and the browser is told to hold back features PFMS never uses.
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated and not request.path.startswith("/static/"):
            response["Cache-Control"] = "private, no-store, max-age=0"
        response.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
        return response
