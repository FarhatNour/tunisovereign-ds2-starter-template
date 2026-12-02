"""GraphQL HTTP endpoint: async Strawberry view that authenticates with the same JWTs as REST."""
from asgiref.sync import sync_to_async
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.exceptions import TokenError, AuthenticationFailed
from strawberry.django.views import AsyncGraphQLView

from .schema_graphql import GQLContext


def _user_from_jwt(request):
    try:
        result = JWTAuthentication().authenticate(request)
    except (TokenError, AuthenticationFailed):
        return None
    return result[0] if result else None


class SovereignGraphQLView(AsyncGraphQLView):
    async def get_context(self, request, response):
        user = await sync_to_async(_user_from_jwt)(request)
        return GQLContext(request=request, user=user)
