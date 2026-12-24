# ruff: noqa: F403, F405

from generate.tasks.task_generators.imports import *


@BaseTaskGenerator.register("22cc237")
class L22cc237(BaseTaskGenerator):


    required_apps: tuple[str, ...] = ("phone", "simple_note", "venmo")
    difficulty: int = 3
    deprecated: bool = False
    return_on_yield: bool = False
    parameters: Munch[str, list[Any]] = Munch(
        MIN_COWORKERS=[10, 9, 8],
        MIN_FRIENDS=[10, 9, 8],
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


        if len(main_user.coworkers) < pm.MIN_COWORKERS.FAIL:
            yield Fail(1)
            return

        if len(main_user.friends) < pm.MIN_FRIENDS.FAIL:
            yield Fail(2)
            return

        contact_relation = self.rolling_get(["coworker", "friend"])
        contact_people = getattr(main_user, pluralize(contact_relation))

        data.datetime = DateTime.now().add(days=2).set_time("afternoon")

        num_dinner_contact_people = self.rolling_get(range_plus(7, 10))

        dinner_contact_people = sample_from_list(
            num_dinner_contact_people,
            contact_people,
        )

        user_id_to_share = {
            models.venmo.User.find_from(contact_person).id: choose_from_range(15, 40)
            for contact_person in dinner_contact_people
        }

        pending_user_ids, paid_user_ids = chunk_list(
            shuffled(list(user_id_to_share.keys())), num_chunks=2
        )
        pending_user_id_to_share = dict_with_keys(user_id_to_share, pending_user_ids)
        paid_user_id_to_share = dict_with_keys(user_id_to_share, paid_user_ids)


        transaction_description = self.rolling_get(
            ["Work Dinner", "Friends Dinner", "Dinner with Colleagues", "Dinner with Friends"]
        )


        for user_id, share in paid_user_id_to_share.items():
            payment_datetime = data.datetime.subtract(days=1).set_time("night")
            venmo_access_token_contact_person = apis.venmo.access_token_from(
                models.venmo.User.by_id(user_id)
            )
            apis.venmo.create_transaction(
                access_token=venmo_access_token_contact_person,
                receiver_email=main_user.email,
                amount=share,
                description=transaction_description,
                _system_datetime=payment_datetime,
            )


        main_restaurant_name, distractor_restaurant_name = StaticData.by_name(
            "RestaurantName"
        ).sample(2)

        note_title_prefix = self.rolling_get(["Work", "Friends"])


        note_title = f"{note_title_prefix} Dinner Expense Shares at {main_restaurant_name}"
        note_content = "# What I paid for whom"
        lines = [
            f"- {contact_person.first_name} => ${user_id_to_share[contact_person.id]}"
            for contact_person in dinner_contact_people
        ]
        lines = shuffled(lines)
        simple_note_access_token = apis.simple_note.access_token_from(main_user)
        apis.simple_note.create_note(
            access_token=simple_note_access_token,
            title=note_title,
            content="\n".join([note_content, *lines]),
            _system_datetime=data.datetime.set_time("morning"),
        )


        note_title = f"{note_title_prefix} Dinner at {distractor_restaurant_name}"
        note_content = "# What I paid for whom"
        lines = [
            f"- {contact_person.first_name} => ${choose_from_range(15, 40)}"
            for contact_person in sample_from_list(choose_from_list([4, 5]), contact_people)
        ]
        lines = shuffled(lines)
        apis.simple_note.create_note(
            access_token=simple_note_access_token,
            title=note_title,
            content="\n".join([note_content, *lines]),
            _system_datetime=data.datetime.subtract(days=choose_from_range(3, 4)).set_time(
                "morning"
            ),
        )

        data.public = Munch(
            contact_relation=contact_relation, transaction_description=transaction_description
        )

        data.private = Munch(pending_user_id_to_share=pending_user_id_to_share)

        data.instruction_template = (
            "I went on a dinner with some of my {{pluralize(contact_relation)}} yesterday. I paid "
            "the entire bill to simplify the payment. I've made a note of individual shares in simple note. "
            "Some people have already sent me their share on venmo. Make payment requests for others "
            'with a description note "{transaction_description}".'
        )
        yield Pass()

    def solution(
        self, main_user: MainUserMunch, apis: ApiCollection, public_data: Munch
    ) -> AnswerType:


        phone_access_token = apis.phone.access_token_from(main_user)


        contact_people = find_all_from_pages(
            apis.phone.search_contacts,
            query=public_data.contact_relation,
            relationship=public_data.contact_relation,
            access_token=phone_access_token,
        )
        contact_person_first_names = list_of(contact_people, "first_name")
        contact_person_emails = list_of(contact_people, "email")

        simple_note_access_token = apis.simple_note.access_token_from(main_user)


        note = find_one_from_pages(
            apis.simple_note.search_notes,
            query=public_data.transaction_description,
            access_token=simple_note_access_token,
            find_by={"created_at__ge": DateTime.yesterday().start_of("day")},
        )


        note_content = apis.simple_note.show_note(
            access_token=simple_note_access_token, note_id=note.note_id
        ).content
        contact_person_to_share = {}
        for line in note_content.split("\n"):
            line = line.strip()
            if line.startswith("-"):
                parts = line.split("=>")
                contact_person_name = parts[0].replace("-", "").strip()
                share = int(parts[1].replace("$", "").strip())
                contact_person_to_share[contact_person_name] = share

        contact_person_first_name_to_email = dict(
            zip(contact_person_first_names, contact_person_emails)
        )
        user_email_to_share = {
            contact_person_first_name_to_email[name]: share
            for name, share in contact_person_to_share.items()
        }

        venmo_access_token = apis.venmo.access_token_from(main_user)


        transactions = find_all_from_pages(
            apis.venmo.show_transactions,
            access_token=venmo_access_token,
            direction="received",
            sort_by="-created_at",
            min_created_at=DateTime.yesterday().to_date_string(),
        )

        dinner_transactions = find_all(
            transactions, description=public_data.transaction_description
        )

        for dinner_transaction in dinner_transactions:
            sender_email = dinner_transaction.sender.email
            if sender_email in user_email_to_share:
                del user_email_to_share[sender_email]


        for email, share in user_email_to_share.items():
            apis.venmo.create_payment_request(
                access_token=venmo_access_token,
                user_email=email,
                amount=share,
                description=public_data.transaction_description,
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


        changed_model_names = models.changed_model_names()
        test.case(changed_model_names, "==", {"venmo.Notification", "venmo.PaymentRequest"})


        (
            added_payment_requests,
            updated_payment_requests,
            removed_payment_requests,
        ) = models.changed_records("venmo.PaymentRequest")
        test.case(len(updated_payment_requests), "==", 0)
        test.case(len(removed_payment_requests), "==", 0)


        test.case(
            dict_of(added_payment_requests, "receiver_id", "amount"),
            "==",
            private_data.pending_user_id_to_share,
            tolerance=1.0,
            freeze_keys=True,
        )
