from django.contrib import admin
from django.contrib.auth import views as auth_views
from django.urls import include, path

from accounts import views as account_views
from accounts.login import GuardedLoginView
from collection import share_views
from cards.views import building_blocks
from collection.home import home

urlpatterns = [
    path("", home, name="home"),
    path("building-blocks/", building_blocks, name="blocks"),
    path("cards/", include("cards.urls")),
    path("collection/", include("collection.urls")),
    path("decks/", include("collection.deck_urls")),
    path("s/<uuid:token>/", share_views.shared_deck, name="shared_deck"),
    path("s/<uuid:token>/copy/", share_views.shared_copy, name="shared_copy"),
    path("login/", GuardedLoginView.as_view(), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
    path("players/", account_views.players, name="players"),
    path("players/password/", account_views.change_password, name="change_password"),
    path("admin/login/", GuardedLoginView.as_view()),  # the same limit on guesses as the login page
    path("admin/", admin.site.urls),
]
