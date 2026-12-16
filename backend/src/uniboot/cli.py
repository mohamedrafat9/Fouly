"""Developer CLI.

Examples:

    python -m uniboot.cli create-user --email dev@example.com --display-name Dev
    python -m uniboot.cli ingest --path "../docs/file.pdf" --document-type knowledge
    python -m uniboot.cli ingest --url https://example.com/page --document-type knowledge
    python -m uniboot.cli list-documents
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from sqlalchemy import func, select

from uniboot.academic.models import Document
from uniboot.academic.sources.common import session_scope
from uniboot.chat.auth import create_user
from uniboot.chat.models import User
from uniboot.core.config import get_settings
from uniboot.rag.ingest import ingest_file, ingest_url
from uniboot.rag.models import DocumentChunk


async def _create_user(args: argparse.Namespace) -> int:
    async with session_scope() as session:
        try:
            created = await create_user(
                session,
                email=args.email,
                display_name=args.display_name,
                api_key=args.api_key,
            )
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        await session.commit()
        print(
            json.dumps(
                {
                    "id": str(created.user.id),
                    "email": created.user.email,
                    "api_key": created.api_key,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    print("Store this API key now; it is not shown again.", file=sys.stderr)
    return 0


async def _ingest(args: argparse.Namespace) -> int:
    settings = get_settings()
    async with session_scope() as session:
        owner_id = None
        if args.owner_email:
            owner = await session.scalar(
                select(User).where(User.email == args.owner_email.strip().lower())
            )
            if owner is None:
                print(f"no user with email {args.owner_email}", file=sys.stderr)
                return 1
            owner_id = owner.id

        if args.url:
            result = await ingest_url(
                session,
                url=args.url,
                document_type=args.document_type,
                owner_id=owner_id,
                settings=settings,
                title=args.title,
                force=args.force,
            )
        elif args.path:
            result = await ingest_file(
                session,
                path=Path(args.path),
                document_type=args.document_type,
                owner_id=owner_id,
                settings=settings,
                title=args.title,
                force=args.force,
            )
        else:
            print("provide --path or --url", file=sys.stderr)
            return 1
        await session.commit()
        print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2))
    return 0


async def _list_documents(args: argparse.Namespace) -> int:
    async with session_scope() as session:
        counts = dict(
            (
                await session.execute(
                    select(DocumentChunk.document_id, func.count()).group_by(
                        DocumentChunk.document_id
                    )
                )
            ).all()
        )
        documents = list(
            (
                await session.scalars(
                    select(Document).order_by(Document.retrieved_at.desc()).limit(args.limit)
                )
            ).all()
        )
        print(
            json.dumps(
                [
                    {
                        "id": str(document.id),
                        "title": document.title,
                        "source_uri": document.source_uri,
                        "document_type": document.document_type,
                        "is_current": document.is_current,
                        "chunks": counts.get(document.id, 0),
                        "owner_id": (document.doc_metadata or {}).get("owner_id"),
                    }
                    for document in documents
                ],
                ensure_ascii=False,
                indent=2,
            )
        )
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="uniboot", description="Uniboot developer CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    user = sub.add_parser("create-user", help="Create an API-key user")
    user.add_argument("--email", required=True)
    user.add_argument("--display-name")
    user.add_argument("--api-key", help="Provide a fixed key instead of generating one")
    user.set_defaults(func=_create_user)

    ingest = sub.add_parser("ingest", help="Ingest a document or URL into the RAG index")
    ingest.add_argument("--path", type=Path)
    ingest.add_argument("--url")
    ingest.add_argument("--document-type", default="knowledge")
    ingest.add_argument("--title")
    ingest.add_argument("--owner-email")
    ingest.add_argument("--force", action="store_true", help="Re-chunk and re-embed")
    ingest.set_defaults(func=_ingest)

    listing = sub.add_parser("list-documents", help="List ingested documents")
    listing.add_argument("--limit", type=int, default=50)
    listing.set_defaults(func=_list_documents)
    return parser


def main() -> None:
    args = _build_parser().parse_args()
    raise SystemExit(asyncio.run(args.func(args)))


if __name__ == "__main__":
    main()
