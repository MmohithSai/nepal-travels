# ponytail: inline event handlers (onclick/onchange) are still allowed because three templates use them.
# Move those into static/js/site.js, then delete the script-src-attr line.
CSP = "; ".join(
    [
        "default-src 'self'",
        "script-src 'self' https://*.razorpay.com",  # no inline <script> blocks: put code in static/js/site.js
        "script-src-attr 'unsafe-inline'",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' data: https://fonts.gstatic.com",
        "img-src 'self' data: https:",
        "connect-src 'self' https://*.razorpay.com",
        "frame-src https://*.razorpay.com",
        "form-action 'self' https://*.razorpay.com",
        "object-src 'none'",
        "base-uri 'self'",
        "frame-ancestors 'none'",
    ]
)


def content_security_policy(get_response):
    """Tell the browser which sources this site loads from, so injected scripts do not run."""

    def middleware(request):
        response = get_response(request)
        response.headers.setdefault("Content-Security-Policy", CSP)
        return response

    return middleware
