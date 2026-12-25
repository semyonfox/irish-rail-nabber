import { Navigate, useLocation, useParams } from "react-router-dom";
import { movedTo } from "../utils/paths";

export default function Moved() {
  const { pathname, search } = useLocation();
  const { stopId } = useParams();
  return <Navigate replace to={movedTo(pathname, search, stopId)} />;
}
