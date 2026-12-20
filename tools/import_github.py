"""Read accessible GitHub project issues, comments and referenced work using gh."""
import json
import os
import subprocess
import time


def graphql(query, **variables):
    for attempt in range(4):
        p = subprocess.run(["gh", "api", "graphql", "--input", "-"],
                           input=json.dumps(dict(query=query, variables=variables)).encode(),
                           capture_output=True, timeout=120)
        if p.returncode == 0:
            result = json.loads(p.stdout)
            if not result.get("errors"):
                return result["data"]
        if attempt == 3:
            raise RuntimeError(p.stderr.decode()[:300])
        time.sleep(2 ** attempt)


def pages(query, key, **variables):
    while True:
        conn = key(graphql(query, **variables))
        yield from conn["nodes"]
        if not conn["pageInfo"]["hasNextPage"]:
            return
        variables["cursor"] = conn["pageInfo"]["endCursor"]


PAGE = "pageInfo{endCursor hasNextPage} totalCount"
COMMENTS = "id url createdAt updatedAt author{login} body"
TYPES = "[CLOSED_EVENT,REOPENED_EVENT,REFERENCED_EVENT,CROSS_REFERENCED_EVENT,CONNECTED_EVENT]"
LINK = """__typename ...on PullRequest{url title mergedAt}
          ...on Issue{url title}"""
EVENTS = """__typename
...on ClosedEvent{id createdAt actor{login} closer{__typename ...on PullRequest{url title mergedAt} ...on Commit{oid url messageHeadline}}}
...on ReopenedEvent{id createdAt actor{login}}
...on ReferencedEvent{id createdAt actor{login} commit{oid url messageHeadline}}
...on CrossReferencedEvent{id createdAt actor{login} source{LINK}}
...on ConnectedEvent{id createdAt actor{login} subject{LINK}}""".replace("LINK", LINK)
CONN = {"comments": ("", COMMENTS), "timelineItems": (",itemTypes:"+TYPES, EVENTS)}


def connection(name, after=""):
    options, fields = CONN[name]
    return name+"(first:20"+after+options+"){"+PAGE+" nodes{"+fields+"}}"


def fetch():
    boards = list(pages("""query($cursor:String){organization(login:"GuicedEE"){
        projectsV2(first:50,after:$cursor){PAGE nodes{id number title createdAt closed url public items{totalCount}}}}}""".replace("PAGE", PAGE),
        lambda data: data["organization"]["projectsV2"]))

    for board in boards:
        query = """query($id:ID!,$cursor:String){node(id:$id){...on ProjectV2{
          items(first:25,after:$cursor){PAGE nodes{id type isArchived
          status:fieldValueByName(name:"Status"){...on ProjectV2ItemFieldSingleSelectValue{name}}
          content{...on Issue{id number url title body createdAt updatedAt closedAt state stateReason
          repository{nameWithOwner visibility} author{login} CONNECTIONS}}}}}}}"""
        query = query.replace("PAGE", PAGE).replace("CONNECTIONS"," ".join(map(connection,CONN)))
        items = list(pages(query, lambda data: data["node"]["items"], id=board["id"]))
        for item in items:
            issue = item.get("content")
            if not issue or not issue.get("id"):
                continue
            for name in CONN:
                conn = issue[name]
                if conn["pageInfo"]["hasNextPage"]:
                    more = "query($id:ID!,$cursor:String){node(id:$id){...on Issue{"+connection(name,",after:$cursor")+"}}}"
                    conn["nodes"].extend(pages(more,lambda data:data["node"][name],
                        id=issue["id"], cursor=conn["pageInfo"]["endCursor"]))
        if len(items) != board["items"]["totalCount"]:
            raise ValueError("Project changed during import. Retry "+board["url"])
        yield board, items
        print(board["number"], len(items), board["items"]["totalCount"], flush=True)


# Never turn a GitHub comment or commit reference into an agent call or a claim.
SCHEMA = """
BEGIN;
CREATE TABLE IF NOT EXISTS factory_github_project (
    id text PRIMARY KEY, data jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS factory_github_issue (
    id text PRIMARY KEY, data jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS factory_github_item (
    id text PRIMARY KEY, project_id text REFERENCES factory_github_project,
    issue_id text REFERENCES factory_github_issue, data jsonb NOT NULL);
CREATE TABLE IF NOT EXISTS factory_github_work (
    id text NOT NULL, issue_id text REFERENCES factory_github_issue, data jsonb NOT NULL,
    PRIMARY KEY (issue_id,id));
CREATE TEMP TABLE incoming (data jsonb);
COPY incoming FROM STDIN;
"""
MERGE = """
INSERT INTO factory_github_project
SELECT data->>'id',data FROM incoming WHERE data->>'category'='project'
ON CONFLICT(id) DO UPDATE SET data=excluded.data;
INSERT INTO factory_github_issue
SELECT data->>'id',data FROM incoming WHERE data->>'category'='issue'
ON CONFLICT(id) DO UPDATE SET data=excluded.data;
INSERT INTO factory_github_item
SELECT data->>'id',data->>'project',data->>'issue',data FROM incoming WHERE data->>'category'='item'
ON CONFLICT(id) DO UPDATE SET data=excluded.data,project_id=excluded.project_id,issue_id=excluded.issue_id;
INSERT INTO factory_github_work
SELECT data->>'id',data->>'issue',data FROM incoming WHERE data->>'category'='work'
ON CONFLICT(issue_id,id) DO UPDATE SET data=excluded.data;
COMMIT;
"""


def records(projects):
    issues = {}
    for board, items in projects:
        yield dict(board, category="project")
        for item in items:
            issue = item.get("content")
            if item["type"] != "ISSUE" or not issue or not issue.get("id"):
                print("Skipped", board["number"], item["type"])
                continue
            yield dict(category="item", id=item["id"], project=board["id"], issue=issue["id"],
                       status=(item.get("status") or {}).get("name"), archived=item["isArchived"])
            issues[issue["id"]] = issue
    for issue in issues.values():
        yield dict({k:v for k,v in issue.items() if k not in CONN}, category="issue")
        for name in CONN:
            connection_data = issue[name]
            if len(connection_data["nodes"]) != connection_data["totalCount"]:
                raise ValueError("Incomplete issue history for "+issue["url"])
            for entry in connection_data["nodes"]:
                yield dict(entry, category="work", issue=issue["id"],
                           kind=entry.get("__typename","Comment"))


def load(projects):
    # COPY text needs a second layer of backslash escaping. No source text goes into SQL.
    lines = [json.dumps(row, ensure_ascii=False).replace("\\","\\\\")
             for row in records(projects)]
    sql = SCHEMA+"\n".join(lines)+"\n\\.\n"+MERGE
    subprocess.run(["psql","-X","-w","-v","ON_ERROR_STOP=1","-h","127.0.0.1",
                    "-p","5432","-U",os.environ.get("PGUSER","postgres"),"-d","darkfactory_ide"],
                   env=dict(os.environ,PGCLIENTENCODING="UTF8"), input=sql.encode(), check=True)


def refresh_visibility():
    """Refresh just access metadata for previously imported items."""
    db = ["psql", "-X", "-w", "-v", "ON_ERROR_STOP=1", "-h", "127.0.0.1",
          "-p", "5432", "-U", os.environ.get("PGUSER", "postgres"), "-d", "darkfactory_ide"]
    ids = subprocess.check_output(db + ["-Atc", """
        SELECT id FROM factory_github_project UNION ALL SELECT id FROM factory_github_issue
        """]).decode().splitlines()
    updates = []
    for start in range(0, len(ids), 80):
        result = graphql("""query($ids:[ID!]!){nodes(ids:$ids){
          ...on ProjectV2{id public} ...on Issue{id repository{nameWithOwner visibility}}}}""",
                         ids=ids[start:start+80])
        updates.extend(node for node in result["nodes"] if node)
    lines = [json.dumps(row).replace(chr(92), chr(92)*2) for row in updates]
    sql = """BEGIN;
CREATE TEMP TABLE access_metadata(data jsonb);
COPY access_metadata FROM STDIN;
""" + "\n".join(lines) + r"""
\.
UPDATE factory_github_project p SET data = p.data || jsonb_build_object('public',
    coalesce((SELECT m.data->'public' FROM access_metadata m WHERE m.data->>'id'=p.id),'false'::jsonb));
UPDATE factory_github_issue i SET data = jsonb_set(i.data,'{repository}',
    coalesce((SELECT m.data->'repository' FROM access_metadata m WHERE m.data->>'id'=i.id),
             (i.data->'repository') - 'visibility'));
COMMIT;
"""
    subprocess.run(db, input=sql.encode(), check=True)


if __name__ == "__main__":
    import sys
    if sys.argv[1:] == ["--visibility-only"]:
        refresh_visibility()
    else:
        load(fetch())
