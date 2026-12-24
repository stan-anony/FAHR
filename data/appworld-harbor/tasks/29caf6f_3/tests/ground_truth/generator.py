# ruff: noqa: F403, F405

from generate.tasks.task_generators.imports import *


@BaseTaskGenerator.register("29caf6f")
class L29caf6f(BaseTaskGenerator):


    required_apps: tuple[str, ...] = ("phone", "simple_note")
    difficulty: int = 2
    deprecated: bool = False
    return_on_yield: bool = False
    parameters: Munch[str, list[Any]] = Munch(
        MIN_MESSAGES=[3],
        MIN_RELATED_PEOPLE=[5, 4, 3],
        MIN_MOVIES=[10, 9, 8],
        MIN_DIRECTORS=[5, 4, 3],
        MIN_MOVIES_OF_DIRECTOR=[2, 1],
        MAX_MOVIES_OF_DIRECTOR=[8],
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


        if main_user.is_manager:
            yield Fail(1)
            return

        relation = self.rolling_get(["friend", "non_manager_coworker"])

        related_people = getattr(main_user, pluralize(relation))

        phone_user = models.phone.User.find_from(main_user)
        related_people_ = []
        for related_person in related_people:
            related_person_phone_user = models.phone.User.find_from(related_person)
            num_received_messages = models.phone.GlobalTextMessage.count(
                sender_id=related_person_phone_user.id,
                receiver_id=phone_user.id,
            )
            if num_received_messages >= pm.MIN_MESSAGES.VALUE:
                related_people_.append(related_person)
        related_people = related_people_

        if len(related_people) < pm.MIN_RELATED_PEOPLE.FAIL:
            yield Fail(2)
            return

        related_person = choose_from_list(related_people)


        simple_note_user = models.simple_note.User.find_from(main_user)
        notes = simple_note_user.notes
        notes = [
            note
            for note in notes
            if "movie" in note.title.lower() and "recommendation" in note.title.lower()
        ]
        if len(notes) != 1 or notes[0].title != "Movie Recommendations":
            yield Fail(3)
            return

        note = notes[0]
        if len(note.data) < pm.MIN_MOVIES.FAIL:
            yield Fail(4)
            return


        director_name_to_movie_titles = dict_list_of(note.data, "director", "movie")

        if len(director_name_to_movie_titles) < pm.MIN_DIRECTORS.FAIL:
            yield Fail(5)
            return

        for movie_titles in director_name_to_movie_titles.values():
            for movie_title in movie_titles:
                if "," in movie_title or "and" in movie_title:
                    yield Fail(6)
                    return

        director_names = shuffled(list(director_name_to_movie_titles.keys()))

        for director_name in director_names:

            if director_name in self.used.director_names:
                continue

            director_movie_titles = director_name_to_movie_titles[director_name]

            num_movies_of_director = len(director_movie_titles)
            if (
                num_movies_of_director < pm.MIN_MOVIES_OF_DIRECTOR.FAIL
                or num_movies_of_director > pm.MAX_MOVIES_OF_DIRECTOR.FAIL
            ):
                continue

            if len(unique(director_movie_titles)) != len(director_movie_titles):
                continue

            non_director_movie_titles = subtract_lists(
                unique(flatten(director_name_to_movie_titles.values())),
                director_movie_titles,
            )

            continue_ = False
            for non_director_movie_title in non_director_movie_titles:
                for director_movie_title in director_movie_titles:
                    if non_director_movie_title.lower() in director_movie_title.lower():
                        continue_ = True
                        break
            if continue_:
                continue


            create.phone_text_conversation(
                messages=[
                    {
                        "sender_phone_number": related_person.phone_number,
                        "receiver_phone_number": main_user.phone_number,
                        "text": (
                            "Hey, I'm planning to watch a movie. "
                            f"Do you have any recommendations for a movie from {director_name}?"
                        ),
                        "datetime": DateTime.now().subtract_range(hours=(1, 3)),
                    },
                    {
                        "sender_phone_number": main_user.phone_number,
                        "receiver_phone_number": related_person.phone_number,
                        "text": "I do, I'll send them over in a bit.",
                        "add_max_time_delta": {"minutes": 2},
                    },
                ]
            )

            random_songs = sample_from_list(choose_from_range(3, 4), models.spotify.Song.all())
            random_song_titles_text = natural_join(list_of(random_songs, "title"))


            create.phone_text_conversation(
                messages=[
                    {
                        "sender_phone_number": related_person.phone_number,
                        "receiver_phone_number": main_user.phone_number,
                        "text": (
                            "I am looking for some song recommendations. "
                            "What are you listening to these days?"
                        ),
                        "datetime": DateTime.yesterday("afternoon"),
                    },
                    {
                        "sender_phone_number": main_user.phone_number,
                        "receiver_phone_number": related_person.phone_number,
                        "text": (
                            f"I really like the following songs. {random_song_titles_text} "
                            "I think you'll like them too."
                        ),
                        "add_max_time_delta": {"minutes": 2},
                    },
                    {
                        "sender_phone_number": related_person.phone_number,
                        "receiver_phone_number": main_user.phone_number,
                        "text": "Thanks, I'll check them out.",
                        "add_max_time_delta": {"minutes": 2},
                    },
                ]
            )

            related_person_first_name = related_person.first_name

            related_person_phone_user_id = models.phone.User.find_from(related_person).id

            data.public.related_person_first_name = related_person_first_name

            data.private = Munch(
                related_person_phone_user_id=related_person_phone_user_id,
                director_movie_titles=director_movie_titles,
                non_director_movie_titles=non_director_movie_titles,
            )

            data.instruction_template = (
                "{related_person_first_name} has asked for my movie recommendations via phone text message. "
                "Reply to them with a list of comma-separated movie titles from my Simple Note "
                "account as per their request."
            )

            self.used.director_names.append(director_name)
            yield Pass()
            return
        yield Fail(7)

    def solution(
        self, main_user: MainUserMunch, apis: ApiCollection, public_data: Munch
    ) -> AnswerType:


        phone_access_token = apis.phone.access_token_from(main_user)


        related_person_contact = find_one_from_pages(
            apis.phone.search_contacts,
            access_token=phone_access_token,
            query=public_data.related_person_first_name,
            find_by={"first_name": public_data.related_person_first_name},
        )
        related_person_phone_number = related_person_contact.phone_number


        related_person_message = find_one_from_pages(
            apis.phone.search_text_messages,
            query="recommendation suggestion movie",
            phone_number=related_person_phone_number,
            access_token=phone_access_token,
        )

        director_name = related_person_message.message.split("recommendations for a movie from")[
            1
        ].strip()[:-1]

        simple_note_access_token = apis.simple_note.access_token_from(main_user)

        movie_recommendations_note = find_one_from_pages(
            apis.simple_note.search_notes,
            access_token=simple_note_access_token,
            query="movie recommendation suggestion",
            dont_reorder_pinned=True,
        )

        note_content = apis.simple_note.show_note(
            access_token=simple_note_access_token,
            note_id=movie_recommendations_note.note_id,
        ).content


        content_lines = note_content.split("\n")
        content_lines.pop(0)
        movie_entries = "\n".join(content_lines).split("\n\n")
        director_name_to_movie_titles = {}
        for entry in movie_entries:
            lines = entry.strip().split("\n")
            title = lines[0]
            director = lines[1].replace(" - director", "")[2:]
            if director not in director_name_to_movie_titles:
                director_name_to_movie_titles[director] = []
            director_name_to_movie_titles[director].append(title)

        movie_titles = director_name_to_movie_titles[director_name]

        reply_message = ", ".join(movie_titles)


        apis.phone.send_text_message(
            phone_number=related_person_phone_number,
            message=reply_message,
            access_token=phone_access_token,
        )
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


        test.case(
            models.changed_model_names(),
            "==",
            {"phone.GlobalTextMessage", "phone.UserTextMessage"},
        )

        _, _, removed_user_text_messages = models.changed_records("phone.UserTextMessage")
        test.case(len(removed_user_text_messages), "==", 0)

        added_global_text_messages, _, _ = models.changed_records("phone.GlobalTextMessage")
        test.case(len(added_global_text_messages), "==", 1)
        added_global_text_message = added_global_text_messages[0]

        test.case(
            added_global_text_message.receiver_id,
            "==",
            private_data.related_person_phone_user_id,
        )


        test.case(
            added_global_text_message.receiver.first_name,
            "==",
            public_data.related_person_first_name,
        )


        test.case(
            private_data.director_movie_titles,
            "all in",
            added_global_text_message.message,
            normalize_text=True,
        )


        test.case(
            private_data.non_director_movie_titles,
            "all not in",
            added_global_text_message.message,
            normalize_text=True,
        )
