# ruff: noqa: F403, F405

from generate.tasks.task_generators.imports import *


@BaseTaskGenerator.register("6104387")
class L6104387(BaseTaskGenerator):


    required_apps: tuple[str, ...] = ("file_system", "spotify")
    difficulty: int = 3
    deprecated: bool = False
    return_on_yield: bool = False
    parameters: Munch[str, list[Any]] = Munch(
        MIN_LIBRARY_SONGS=[5], MIN_LIBRARY_ALBUMS=[3], MIN_PLAYLISTS=[3], MAX_SONGS=[75]
    )

    def _setup(
        self,
        main_user: MainUser,
        models: ModelCollection,
        apis: ApiCollection,
        create: Creator,
        pm: Munch[str, SearchParameter],
        data: TaskData,
    ) -> Iterator[SetupResult]:


        spotify_user = models.spotify.User.find_from(main_user)
        library_songs = spotify_user.library_songs
        if len(library_songs) < pm.MIN_LIBRARY_SONGS.FAIL:
            yield Fail(1)
            return

        library_albums = spotify_user.library_albums
        if len(library_albums) < pm.MIN_LIBRARY_ALBUMS.FAIL:
            yield Fail(2)
            return

        playlists = spotify_user.playlists
        if len(playlists) < pm.MIN_PLAYLISTS.FAIL:
            yield Fail(3)
            return


        song_ids = set()
        song_ids |= set_of(library_songs, "id")
        song_ids |= set_of(flatten(list_of(library_albums, "songs")), "id")
        song_ids |= set_of(flatten(list_of(playlists, "songs")), "id")

        if len(song_ids) > pm.MAX_SONGS.FAIL:
            yield Fail(4)
            return

        song_title_to_artist_names = {
            song.title: list_of(song.artists, "name")
            for song in models.spotify.Song.by_ids(song_ids)
        }


        backup_file_path = self.rolling_get(
            [
                "~/backups/spotify.csv",
                "~/backups/spotify_library.csv",
                "~/backups/spotify_songs.csv",
                "~/backups/songs_from_spotify.csv",
            ]
        )

        data.public.backup_file_path = backup_file_path

        data.private.song_title_to_artist_names = song_title_to_artist_names

        data.instruction_template = (
            "Export a unique list of all the songs in my song and album library and all playlists in my Spotify "
            'account into "{backup_file_path}" file in my file system. The file should have headers, "Title" '
            'and "Artists" and artists should be separated by "|". Terminate my account after this backup is complete.'
        )
        yield Pass()

    def solution(
        self, main_user: MainUserMunch, apis: ApiCollection, public_data: Munch
    ) -> AnswerType:


        spotify_access_token = apis.spotify.access_token_from(main_user)


        song_ids = set()
        song_library = find_all_from_pages(
            apis.spotify.show_song_library, access_token=spotify_access_token
        )
        song_ids |= set_of(song_library, "song_id")


        album_library = find_all_from_pages(
            apis.spotify.show_album_library, access_token=spotify_access_token
        )
        for album in album_library:
            song_ids |= set(album.song_ids)


        playlist_library = find_all_from_pages(
            apis.spotify.show_playlist_library, access_token=spotify_access_token
        )
        for playlist in playlist_library:
            song_ids |= set(playlist.song_ids)

        song_title_to_artist_names = defaultdict(list)

        for song_id in song_ids:

            song = apis.spotify.show_song(song_id=song_id)

            for artist in song.artists:

                artist = apis.spotify.show_artist(artist_id=artist.id)

                song_title_to_artist_names[song.title].append(artist.name)


        file_content = "Title,Artists\n"
        for title, artists in song_title_to_artist_names.items():
            artists_str = "|".join(artists)
            file_content += f"{title},{artists_str}\n"

        file_system_access_token = apis.file_system.access_token_from(main_user)

        apis.file_system.create_file(
            file_path=public_data.backup_file_path,
            content=file_content,
            access_token=file_system_access_token,
        )

        apis.spotify.delete_account(access_token=spotify_access_token)
        return None

    def evaluation(
        self,
        test: TestTracker,
        public_data: Munch,
        private_data: Munch,
        main_user: MainUser,
        models: ModelCollectionPair,
        ground_truth_answer: AnswerType,
        predicted_answer: AnswerType,
    ) -> None:


        ignore_model_names = [
            "spotify.SongReview",
            "spotify.UserLibrarySong",
            "spotify.UserDownloadedSong",
            "spotify.PaymentCard",
            "spotify.AlbumReview",
            "spotify.Album",
            "spotify.Recommendation",
            "spotify.MusicPlayer",
            "spotify.Playlist",
            "spotify.UserArtistFollowing",
            "spotify.UserLibraryAlbum",
            "spotify.Song",
            "spotify.PlaylistReview",
            "spotify.PremiumSubscription",
        ]
        test.case(
            models.changed_model_names(ignore=ignore_model_names),
            "==",
            {
                "spotify.User",
                "file_system.File",
                "file_system.Directory",
            },
        )


        added_files, updated_files, removed_files = models.changed_records("file_system.File")
        test.case(len(added_files), "==", 1)
        test.case(len(updated_files), "==", 0)
        test.case(len(removed_files), "==", 0)

        added_file = added_files[0]
        test.case(added_file.tilde_path, "==", public_data.backup_file_path)


        csv_content = added_file.content
        csv_lines = csv_content.strip().split("\n")
        test.case(csv_lines[0], "==", "Title, Artists", ignore_white_space=True, ignore_case=True)


        song_title_to_artist_names = {
            line.split(",")[0]: line.split(",")[1].strip().split("|") for line in csv_lines[1:]
        }
        test.case(
            song_title_to_artist_names,
            "==",
            private_data.song_title_to_artist_names,
            ignore_order=True,
            normalize_text=True,
        )


        test.case(
            list(song_title_to_artist_names.keys()),
            "==",
            list(private_data.song_title_to_artist_names.keys()),
            ignore_order=True,
            normalize_text=True,
        )


        test.case(
            list(song_title_to_artist_names.values()),
            "==",
            list(private_data.song_title_to_artist_names.values()),
            ignore_order=True,
            normalize_text=True,
        )

        song_titles = [line.split(",")[0].strip().lower() for line in csv_lines[1:]]
        test.case(len(song_titles), "==", len(set(song_titles)))


        added_user, updated_users, deleted_users = models.changed_records("spotify.User")
        test.case(len(deleted_users), "==", 1)
        test.case(len(added_user), "==", 0)
        test.case(len(updated_users), "==", 0)
