# ruff: noqa: F403, F405

from generate.tasks.task_generators.imports import *


@BaseTaskGenerator.register("b0a8eae")
class Lb0a8eae(BaseTaskGenerator):


    required_apps: tuple[str, ...] = ("simple_note", "spotify")
    difficulty: int = 3
    deprecated: bool = False
    return_on_yield: bool = False
    parameters: Munch[str, list[Any]] = Munch(MIN_PLAYLISTS=[8, 7, 6, 5])

    def _setup(
        self,
        main_user: MainUser,
        models: ModelCollection,
        apis: ApiCollection,
        create: Creator,
        pm: Munch[str, SearchParameter],
        data: TaskData,
    ) -> Iterator[SetupResult]:


        go_to_next_day = self.rolling_get([TUESDAY, WEDNESDAY, THURSDAY, FRIDAY])
        data.datetime = DateTime.now().next(go_to_next_day).set_time("morning")

        spotify_user = models.spotify.User.find_from(main_user)
        playlists = spotify_user.playlists
        if len(playlists) < pm.MIN_PLAYLISTS.FAIL:
            yield Fail(1)


        note_title = StaticData.by_name("WorkoutWeekPlan").items_title
        simple_note_user = models.simple_note.User.find_from(main_user)
        note = models.simple_note.Note.find_one(user_id=simple_note_user.id, title=note_title)

        workout_plans = note.data["day_plans"]

        current_day = DateTime.now().strftime("%A")

        day_to_workout_duration_mins = {
            WeekDay(workout["day"]).number(): workout["duration_mins"] for workout in workout_plans
        }

        if len(set(day_to_workout_duration_mins.values())) < 4:
            yield Fail(2)

        workout_duration_mins = next(
            workout["duration_mins"]
            for workout in workout_plans
            if workout["day"].lower() == current_day.lower()
        )

        if workout_duration_mins == min(day_to_workout_duration_mins.values()):
            yield Fail(3)
        if workout_duration_mins == max(day_to_workout_duration_mins.values()):
            yield Fail(4)

        spotify_access_token = apis.spotify.access_token_from(main_user)
        spotify_user = models.spotify.User.find_from(main_user)
        playlists = spotify_user.playlists
        for playlist in playlists:
            for song in playlist.songs:
                apis.spotify.remove_song_from_playlist(
                    access_token=spotify_access_token,
                    playlist_id=playlist.id,
                    song_id=song.id,
                )

        all_songs = models.spotify.Song.find_all()


        long_enough_playlist = choose_from_list(playlists)
        not_long_enough_playlists = subtract_lists(playlists, [long_enough_playlist])


        playlist_duration = 0
        for song in shuffled(all_songs):
            if playlist_duration >= workout_duration_mins:
                break
            apis.spotify.add_song_to_playlist(
                access_token=apis.spotify.access_token_from(main_user),
                playlist_id=long_enough_playlist.id,
                song_id=song.id,
            )
            playlist_duration += song.duration
            all_songs.remove(song)

        for playlist in not_long_enough_playlists:


            playlist_duration = 0
            for song in all_songs:
                if (
                    playlist_duration >= workout_duration_mins - 15
                    and playlist_duration < workout_duration_mins
                ):
                    break
                if playlist_duration + song.duration <= workout_duration_mins - 5:
                    apis.spotify.add_song_to_playlist(
                        access_token=spotify_access_token,
                        playlist_id=playlist.id,
                        song_id=song.id,
                    )
                    playlist_duration += song.duration


        apis.spotify.pause_music(raise_on_failure=False, access_token=spotify_access_token)

        apis.spotify.clear_song_queue(access_token=spotify_access_token)


        note_title = self.rolling_get(
            [
                "Weekly Workout Plan",
                "Exercise Plan",
                "Workout Schedule for the Week",
                "Weekly Workout Schedule",
            ]
        )


        apis.simple_note.update_note(
            note_id=note.id,
            title=note_title,
            access_token=apis.simple_note.access_token_from(main_user),
            _system_datetime=note.created_at,
        )

        data.private.long_enough_playlist_song_ids = list_of(long_enough_playlist.songs, "id")
        data.private.workout_duration_mins = workout_duration_mins

        data.instruction_template = (
            "Start playing a playlist on Spotify that has enough songs for my workout today. "
            "I do not want to have to change the playlist in the middle of my workout. "
            "The workout plan is in Simple Note."
        )
        yield Pass()

    def solution(
        self, main_user: MainUserMunch, apis: ApiCollection, public_data: Munch
    ) -> AnswerType:


        simple_note_access_token = apis.simple_note.access_token_from(main_user)

        workout_notes = find_all_from_pages(
            apis.simple_note.search_notes, access_token=simple_note_access_token, query="workout"
        )

        workout_note = find_one(workout_notes, title__has_any_substrings=["workout", "exercise"])

        workout_content = apis.simple_note.show_note(
            note_id=workout_note.note_id, access_token=simple_note_access_token
        ).content

        for day_plan in workout_content.split("\n\n"):
            weekday = day_plan.split("\n")[0].split("day: ")[-1].strip()
            if weekday.lower() == DateTime.now().strftime("%A").lower():
                workout_duration_mins = int(
                    day_plan.split("\n")[-1].split("duration_mins: ")[-1].strip()
                )
                break

        spotify_access_token = apis.spotify.access_token_from(main_user)


        playlists = find_all_from_pages(
            apis.spotify.show_playlist_library, access_token=spotify_access_token
        )

        for playlist in playlists:


            total_duration = sum(
                apis.spotify.show_song(song_id=song_id).duration for song_id in playlist.song_ids
            )

            if total_duration >= workout_duration_mins:

                apis.spotify.play_music(
                    access_token=spotify_access_token, playlist_id=playlist.playlist_id
                )
                break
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


        test.case(models.changed_model_names(), "==", {"spotify.MusicPlayer"})

        spotify_user = models.end.spotify.User.find_from(main_user)
        music_player = models.end.spotify.MusicPlayer.find_one(user_id=spotify_user.id)
        test.case(music_player.is_playing, "is_truthy")


        queue_songs = music_player.queue_songs
        total_duration = sum_of(queue_songs, "duration")
        test.case(total_duration, ">=", private_data.workout_duration_mins)


        queue_song_ids = set_of(queue_songs, "id")
        test.case(queue_song_ids, "==", set(private_data.long_enough_playlist_song_ids))
